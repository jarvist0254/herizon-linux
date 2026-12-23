"""Shared context units and operating-profile validation.

Profile registration is not runtime acceptance: callers must verify the named
receipt and current runtime allocation before promoting a configuration. This
module never changes saved settings, historical evidence, or model residency.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import ceil
from threading import RLock


# Temporary legacy configuration and versioned recipe binding mutate the same
# process registry. They must serialize against one another, not separate locks.
MODEL_CONFIGURATION_LOCK = RLock()


@dataclass(frozen=True)
class OperatingProfile:
    model: str
    digest: str
    context_tokens: int
    output_tokens: int
    evidence: str


@dataclass(frozen=True)
class ContextBudget:
    context_tokens: int
    output_tokens: int
    margin_tokens: int
    input_limit: int
    evidence_tokens: int
    evidence_byte_limit: int
    estimator: str = "utf8-byte-upper-bound-v1"


def text_token_bound(text: str) -> int:
    """Fallback bound, NOT a tokenizer count or bytes-per-token average.

For supported byte-fallback tokenizers, each text token consumes at least one
UTF-8 byte. Template/control overhead is reserved separately by the caller.
This intentionally overestimates ordinary prose; unknown tokenizers must not
be advertised as precisely counted. A verified tokenizer may replace this
bound at the request builder without changing units in the policy.
"""
    if not isinstance(text, str):
        raise ValueError("token estimate requires text")
    return len(text.encode("utf-8"))


def _integer(value, name: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer between {low} and {high}")
    return value


def resolve_profile(profile: dict, *, model: str, digest: str,
                    native_context: int) -> OperatingProfile:
    """Validate a registered profile against exact live artifact metadata."""
    if not isinstance(profile, dict):
        raise ValueError("operating profile must be an object")
    native = _integer(native_context, "native context", 512, 1048576)
    if not model or not digest or profile.get("model") != model or profile.get("digest") != digest:
        raise ValueError("operating profile does not match installed model artifact")
    evidence = profile.get("evidence")
    if profile.get("status") != "validated" or not isinstance(evidence, str) or not evidence.strip():
        raise ValueError("operating profile needs validated capacity evidence")
    context = _integer(profile.get("context_tokens"), "context", 512, min(native, 262144))
    output = _integer(profile.get("output_tokens"), "output", 1, context - 1)
    allocate_budget(context, output)
    return OperatingProfile(model, digest, context, output, evidence)


def allocate_budget(context_tokens: int, output_tokens: int, *,
                    required_input_tokens: int = 0) -> ContextBudget:
    """Reserve output and estimation/template margin before optional evidence.

Evidence receives at most one quarter of the window and 64 KiB of transport
text, never more than remaining input. Under the conservative fallback its
byte allowance equals its token bound; these remain separately named units.
"""
    context = _integer(context_tokens, "context", 512, 262144)
    output = _integer(output_tokens, "output", 1, context - 1)
    required = _integer(required_input_tokens, "required input", 0, context)
    margin = max(256, ceil(context / 64))
    input_limit = context - output - margin
    if input_limit <= 0 or required > input_limit:
        raise ValueError("required input exceeds context after output and margin reservation")
    evidence = min(context // 4, 65536, input_limit - required)
    return ContextBudget(context, output, margin, input_limit, evidence, evidence)
