"""One request-budget adapter for exact models and verified text counters.

Call off the event loop: first-use tokenizer loading and local catalog reads are
blocking. The bounded cache stores vocabulary objects, never conversation text.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
from pathlib import Path
from typing import Callable

from li.context_policy import ContextBudget, allocate_budget, text_token_bound

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class RequestPolicy:
    model: str
    context_tokens: int
    budget: ContextBudget
    count: Callable[[str], int]
    estimator: str
    note: str | None = None
    digest: str | None = None

    @property
    def evidence_byte_limit(self) -> int:
        # This is a transport bound only; assembly separately enforces actual
        # evidence tokens. Do not describe 4 bytes as a guaranteed token ratio.
        multiplier = 4 if self.estimator == "artifact-bpe-content-v1" else 1
        return min(65536, self.budget.evidence_tokens * multiplier)


def current_digest(tag: str) -> str | None:
    from li import power
    try:
        rows = power._api("/api/tags", timeout=3).get("models", [])
        return next((item.get("digest") for item in rows if item.get("name") == tag), None)
    except (OSError, ValueError, KeyError):
        return None


@lru_cache(maxsize=8)
def _cached_counter(path: str, sha256: str, size: int, mtime_ns: int):
    from li.model_tokenizer import load_counter
    return load_counter(Path(path), sha256)


def request_policy(model: str, context_tokens: int, *, output_tokens: int | None = None,
                   registry_path: Path | None = None) -> RequestPolicy:
    from farm import config
    spec = config.MODELS.get(model)
    tag = spec.tag if spec is not None else model.removeprefix("ollama:")
    output = min(4096, max(32, context_tokens // 4)) if output_tokens is None else output_tokens
    budget = allocate_budget(context_tokens, output)
    fallback = lambda note: RequestPolicy(tag, context_tokens, budget, text_token_bound,
                                           "utf8-byte-upper-bound-v1", note)
    try:
        if registry_path is None:
            policy = json.loads((ROOT / "config/context_policy_v1.json").read_text())
            path = (ROOT / policy["tokenizer_registry"]).resolve()
            if not path.is_relative_to(ROOT): raise ValueError("counter registry outside project")
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != policy["tokenizer_registry_sha256"]:
                raise ValueError("counter registry hash mismatch")
        else:
            raw = Path(registry_path).read_bytes()
        rows = json.loads(raw)
        entry = next((item for item in rows if item.get("model") == tag and item.get("status") == "native_tokenizer_matched"), None)
        if entry is None:
            return fallback("No validated artifact tokenizer; conservative text bound")
        digest = current_digest(tag)
        if digest != entry["digest"]:
            return fallback("Installed model changed or is unavailable; conservative text bound")
        path = (ROOT / entry["file"]).resolve()
        if not path.is_relative_to(ROOT): raise ValueError("counter artifact outside project")
        info = path.stat()
        counter = _cached_counter(str(path), entry["sha256"], info.st_size, info.st_mtime_ns)
        return RequestPolicy(tag, context_tokens, budget, counter.count, "artifact-bpe-content-v1", digest=digest)
    except (OSError, ValueError, KeyError, TypeError, ImportError) as exc:
        return fallback(f"Tokenizer unavailable ({type(exc).__name__}); conservative text bound")


def recipe_request_policy(recipe, user_text: str = "") -> RequestPolicy:
    """Assembly intersection, never a sum of independent model windows.

    Draft space is reserved in recipient units, but actual generated drafts
    must still be counted at the next stage: token lengths differ by model.
    Call off the event loop, like request_policy.
    """
    contexts = getattr(recipe, "ctx_override", None) or {}
    operating = getattr(recipe, "operating_profile", None)
    options = {"output_tokens": operating.output_tokens} if operating is not None else {}
    stages = [request_policy(model, contexts.get(model, contexts.get("__all__", 16384)), **options)
              for model in dict.fromkeys(recipe.slots.values())]
    if not stages:
        raise ValueError("recipe has no model stages")
    if len(stages) == 1:
        return stages[0]
    def count(text):
        return max(stage.count(text) for stage in stages)
    context = min(stage.context_tokens for stage in stages)
    margin = max(stage.budget.margin_tokens for stage in stages)
    # The original request remains in the transcript once. The reviewer adds
    # only the draft and a short instruction, not a second copy of user_text.
    draft_reserve = max(stage.budget.output_tokens for stage in stages) + 256
    input_limit = min(stage.budget.input_limit for stage in stages) - draft_reserve
    if input_limit <= 0:
        raise ValueError("recipe context budget cannot reserve its draft and current request")
    evidence = min(input_limit, *(stage.budget.evidence_tokens for stage in stages))
    budget = ContextBudget(context, context - margin - input_limit, margin, input_limit, evidence, evidence)
    return RequestPolicy("recipe-stage-intersection", context, budget, count,
        "stage-counter-maximum-v1", "Includes draft and revision-request reservation; each actual draft is rechecked by its recipient stage")
