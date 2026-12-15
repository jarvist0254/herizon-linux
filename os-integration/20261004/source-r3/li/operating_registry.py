"""Hash-bound operating measurements, separate from sealed legacy profiles.

Loading this registry does not activate routes or migrate saved settings. Live
admission must run under the existing lifecycle lease after context loading.
"""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re

from li.context_policy import allocate_budget

ROOT = Path(__file__).resolve().parents[1]


class OperatingHeadroomError(ValueError):
    """Public diagnostic built only from validated numeric GPU measurements."""
    def __init__(self, available_mib: int, required_mib: int):
        super().__init__(f"insufficient live operating GPU headroom: {available_mib} MiB free; "
                         f"requires {required_mib} MiB. Free GPU memory or explicitly select the smaller-context mode.")


@dataclass(frozen=True)
class MeasuredOperatingProfile:
    id: str
    base_route: str
    model: str
    digest: str
    native_context: int
    context_tokens: int
    output_tokens: int
    think: bool
    temperature: float
    seed: int
    minimum_headroom_mib: int
    evidence: str
    evidence_sha256: str
    num_batch: int | None = None


def _integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("invalid operating-profile integer")
    return value


def _read(root, relative):
    if not isinstance(relative, str) or Path(relative).is_absolute():
        raise ValueError("operating evidence must be project-relative")
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("operating evidence outside project or missing")
    with path.open("rb") as stream:
        raw = stream.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("operating evidence exceeds bounded size")
    return raw


def validate_operating_residency(profile, residents, gpu, *, legacy_memory_receipt=False):
    """Check observed allocation, not a historical memory formula or label."""
    if not isinstance(residents, list) or len(residents) != 1:
        raise ValueError("operating profile requires its exclusive measured model set")
    row = residents[0]
    if (row.get("name") != profile.model or row.get("digest") != profile.digest
            or type(row.get("context_length")) is not int
            or row["context_length"] != profile.context_tokens):
        raise ValueError("operating model artifact or effective context mismatch")
    size = row.get("size")
    if type(size) is not int or size <= 0 or type(row.get("size_vram")) is not int or row["size_vram"] != size:
        raise ValueError("operating profile requires measured full GPU placement")
    if not isinstance(gpu, dict):
        raise ValueError("live operating GPU headroom is NOT_CHECKED")
    total = _integer(gpu.get("total_mib"), 1, 1048576)
    used = _integer(gpu.get("used_mib"), 0, total)
    headroom = total - used
    if "free_mib" in gpu:
        headroom = min(headroom, _integer(gpu["free_mib"], 0, total))
    elif not legacy_memory_receipt:
        raise ValueError("live operating GPU free memory is NOT_CHECKED")
    if headroom < profile.minimum_headroom_mib:
        raise OperatingHeadroomError(headroom, profile.minimum_headroom_mib)
    return {"mode": "concurrent", "profile_id": profile.id,
            "effective_context": row["context_length"], "headroom_mib": headroom,
            "minimum_headroom_mib": profile.minimum_headroom_mib,
            "evidence_sha256": profile.evidence_sha256}


def load_operating_profile(profile_id: str, *, root: Path = ROOT):
    root = Path(root).resolve()
    if not isinstance(profile_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}-v[1-9][0-9]*", profile_id):
        raise ValueError("operating profile requires a versioned identity")
    registry = json.loads(_read(root, "config/operating_profiles_v1.json"))
    if registry.get("version") != 1 or not isinstance(registry.get("profiles"), list):
        raise ValueError("unsupported operating registry")
    entries = [entry for entry in registry["profiles"] if isinstance(entry, dict) and entry.get("id") == profile_id]
    if len(entries) != 1:
        raise ValueError("operating profile missing or duplicated")
    try:
        profile = MeasuredOperatingProfile(**entries[0])
    except TypeError as exc:
        raise ValueError("invalid operating profile fields") from exc
    if (not isinstance(profile.model, str) or not profile.model
            or not isinstance(profile.digest, str) or not re.fullmatch(r"[a-f0-9]{64}", profile.digest)
            or not isinstance(profile.base_route, str)
            or not profile.base_route.startswith(("farm/current:", "farm/arm:", "farm/experimental:"))):
        raise ValueError("invalid operating model or legacy base route")
    native = _integer(profile.native_context, 512, 1048576)
    _integer(profile.context_tokens, 512, min(native, 262144))
    allocate_budget(profile.context_tokens, profile.output_tokens)
    _integer(profile.minimum_headroom_mib, 512, 32768)
    _integer(profile.seed, 0, 2**31 - 1)
    if profile.num_batch is not None:
        _integer(profile.num_batch, 1, 2048)
    if type(profile.think) is not bool or type(profile.temperature) not in (int, float) or not 0 <= profile.temperature <= 2:
        raise ValueError("invalid operating generation settings")
    # The accepted v1 probe fixes these values in its native-client setup.
    # Its receipt varies only think/output; other sampling needs new evidence.
    if profile.temperature != 0 or profile.seed != 73:
        raise ValueError("operating sampling differs from the audited v1 probe")
    raw = _read(root, profile.evidence)
    if hashlib.sha256(raw).hexdigest() != profile.evidence_sha256:
        raise ValueError("operating evidence hash mismatch")
    receipt = json.loads(raw)
    if receipt.get("num_batch") != profile.num_batch:
        raise ValueError("operating batch differs from measured evidence")
    generation_options = {"think": profile.think, "max_tokens": profile.output_tokens}
    if profile.num_batch is not None:
        generation_options.update(temperature=profile.temperature, seed=profile.seed)
    if (receipt.get("status") != "passed" or receipt.get("model") != profile.model
            or receipt.get("model_digest") != profile.digest
            or receipt.get("requested_context") != profile.context_tokens
            or receipt.get("generation_options") != generation_options):
        raise ValueError("operating evidence settings or artifact mismatch")
    samples = receipt.get("samples")
    if not isinstance(samples, list) or len(samples) < 2 or len({s.get("variant") for s in samples}) < 2:
        raise ValueError("operating evidence needs distinct completed quality samples")
    for sample in samples:
        final = sample.get("final") or {}
        quality = sample.get("quality") or {}
        checks = quality.get("checks") or {}
        budget = final.get("context_budget") or {}
        if (sample.get("status") != "completed" or quality.get("passed") is not True
                or not checks or any(value is not True for value in checks.values())
                or final.get("done") is not True or final.get("done_reason") != "stop"
                or type(final.get("prompt_eval_count")) is not int
                or final["prompt_eval_count"] <= 16384
                or budget.get("requested_context") != profile.context_tokens
                or budget.get("effective_context") != profile.context_tokens
                or budget.get("output_reserved") != profile.output_tokens):
            raise ValueError("operating evidence has incomplete quality or effective context")
    gpu_samples = receipt.get("gpu_samples")
    if not isinstance(gpu_samples, list) or not gpu_samples:
        raise ValueError("operating evidence GPU headroom is NOT_CHECKED")
    for gpu in gpu_samples:
        # Preserve immutable older receipts' stated total-minus-used basis;
        # current runtime admission separately requires driver free memory.
        validate_operating_residency(profile, receipt.get("residency_loaded"), gpu,
                                    legacy_memory_receipt=profile.num_batch is None)
    return profile
