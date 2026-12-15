"""Request-local operating recipe bindings; never promotion or admission proof.

Only an accepted profile resolver should call this adapter in production. It
does not declare memory capacity, alter sealed receipts, or select a default.
The caller must install the validated operating admission check before dispatch.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, replace
import hashlib
import json
import re

from li.context_policy import MODEL_CONFIGURATION_LOCK, allocate_budget


def bind_measured_profile(recipe, profile, *, live_admission):
    """Bind audited settings without inheriting a legacy capacity certificate.

    The caller owns loading and the shared lifecycle lease. Admission is a
    required fresh-state callback, not a claim made by the binding operation.
    """
    if not callable(live_admission):
        raise ValueError("operating recipe requires live admission")
    result = bind_recipe_contexts(recipe, {profile.model: profile.context_tokens}, profile_id=profile.id)
    node = result
    while node is not None:
        node.operating_profile = profile
        node._require_fit = live_admission
        node = getattr(node, "base", None)
    return result


def bind_recipe_contexts(recipe, contexts_by_tag: dict[str, int], *, profile_id: str):
    """Clone topology and specs so conversation, tools and nested repair agree.

    Registry recipe instances and their legacy model specs remain untouched.
    A content-addressed spec namespace permits identical bindings to be reused
    without permitting two operating profiles to overwrite one another.
    """
    from farm import config
    if not isinstance(profile_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}-v[1-9][0-9]*", profile_id):
        raise ValueError("operating profile requires an explicit versioned identity")
    if not isinstance(contexts_by_tag, dict):
        raise ValueError("operating contexts require an exact-model mapping")
    with MODEL_CONFIGURATION_LOCK:
        nodes = []
        node = recipe
        while node is not None:
            if any(node is item for item in nodes):
                raise ValueError("cyclic recipe topology")
            nodes.append(node)
            node = getattr(node, "base", None)
        keys = tuple(dict.fromkeys(key for node in nodes for key in node.slots.values()))
        original_specs = {key: config.MODELS[key] for key in keys}
        if not keys or set(contexts_by_tag) != {spec.tag for spec in original_specs.values()}:
            raise ValueError("operating contexts must cover exactly every recipe model")
        for value in contexts_by_tag.values():
            if type(value) is not int:
                raise ValueError("operating context must be an integer")
            allocate_budget(value, min(4096, max(32, value // 4)))
        aliases, specs = {}, {}
        for key, spec in original_specs.items():
            context = contexts_by_tag[spec.tag]
            identity = json.dumps({"profile": profile_id, "spec": asdict(spec), "context": context},
                                  sort_keys=True, separators=(",", ":"))
            stable = "operating_" + hashlib.sha256(identity.encode()).hexdigest()[:24]
            aliases[key] = stable
            specs[stable] = replace(spec, key=stable, ctx_default=context)
        for stable, spec in specs.items():
            existing = config.MODELS.get(stable)
            if existing is not None and existing != spec:
                raise RuntimeError("operating model namespace collision")
        result = deepcopy(recipe)
        node = result
        while node is not None:
            node.slots = {role: aliases[key] for role, key in node.slots.items()}
            node.ctx_override = {aliases[key]: contexts_by_tag[original_specs[key].tag]
                                 for key in original_specs if aliases[key] in node.slots.values()}
            node.operating_profile_id = profile_id
            node = getattr(node, "base", None)
        config.MODELS.update(specs)
        return result
