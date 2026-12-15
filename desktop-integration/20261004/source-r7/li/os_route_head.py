"""Standalone advisory route classifier over the verified semantic encoder."""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path


ROUTE_LABELS = ("apps", "autofill", "diagnose", "documents", "intent", "refuse", "system")
SCHEMA = "herizon-os-route-head-v1"


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class OSRouteHead:
    """Predict a route candidate without granting permission or creating actions."""

    def __init__(self, predictor, manifest_path):
        import torch
        from safetensors.torch import load_file

        self.predictor = predictor
        self.manifest_path = Path(manifest_path).resolve(strict=True)
        if self.manifest_path.stat().st_size > 65536:
            raise ValueError("route-head manifest exceeds bound")
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA:
            raise ValueError("unsupported route-head manifest")
        if manifest.get("labels") != list(ROUTE_LABELS):
            raise ValueError("route-head label order mismatch")
        if manifest.get("advisory_only") is not True or manifest.get("score_calibration") != "uncalibrated":
            raise ValueError("route-head must be marked advisory and uncalibrated")
        expected_encoder = manifest.get("encoder_sha256")
        files = getattr(getattr(predictor, "assets", None), "data", {}).get("components", {}).get("semantic", {}).get("files", {})
        actual_encoder = getattr(predictor, "encoder_sha256", None) or files.get("model.safetensors")
        if not isinstance(expected_encoder, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_encoder):
            raise ValueError("invalid route-head encoder digest")
        if expected_encoder != actual_encoder:
            raise ValueError("route-head encoder digest does not match selected semantic model")
        weight_name = manifest.get("weight_file")
        if not isinstance(weight_name, str) or Path(weight_name).name != weight_name or weight_name in {"", ".", ".."}:
            raise ValueError("invalid route-head weight path")
        weight_path = self.manifest_path.parent / weight_name
        if not weight_path.is_file() or _file_sha256(weight_path) != manifest.get("weight_sha256"):
            raise ValueError("route-head weight digest mismatch")
        length = manifest.get("max_length")
        dimension = manifest.get("feature_dimension")
        threshold = manifest.get("decision_threshold")
        if type(length) is not int or not 16 <= length <= 512:
            raise ValueError("invalid route-head sequence length")
        if type(dimension) is not int or not 1 <= dimension <= 8192:
            raise ValueError("invalid route-head feature dimension")
        if not isinstance(threshold, (int, float)) or isinstance(threshold, bool) or not 0 <= threshold <= 1:
            raise ValueError("invalid route-head decision threshold")
        if getattr(predictor, "config", {}).get("length") != length:
            raise ValueError("route-head sequence length differs from semantic encoder")
        state = load_file(str(weight_path), device="cpu")
        if set(state) != {"weight", "bias"}:
            raise ValueError("route-head weight schema mismatch")
        if tuple(state["weight"].shape) != (len(ROUTE_LABELS), dimension) or tuple(state["bias"].shape) != (len(ROUTE_LABELS),):
            raise ValueError("route-head tensor shape mismatch")
        if not torch.isfinite(state["weight"]).all() or not torch.isfinite(state["bias"]).all():
            raise ValueError("route-head tensors must be finite")
        self.linear = torch.nn.Linear(dimension, len(ROUTE_LABELS))
        with torch.no_grad():
            self.linear.weight.copy_(state["weight"])
            self.linear.bias.copy_(state["bias"])
        self.linear.eval()
        self.max_length = length
        self.threshold = float(threshold)
        self.labels = ROUTE_LABELS

    def predict(self, text: str) -> dict:
        import torch

        if not isinstance(text, str) or not text.strip() or len(text) > 4096:
            raise ValueError("route-head input bound exceeded")
        full = self.predictor.tokenizer(text, "", truncation=False)
        inputs = self.predictor.tokenizer(text, "", truncation=True, max_length=self.max_length,
                                          return_tensors="pt")
        sequence = full.get("input_ids", [])
        if sequence and isinstance(sequence[0], list):
            token_count = len(sequence[0])
        else:
            token_count = len(sequence)
        input_truncated = token_count > self.max_length
        model = self.predictor.model
        model.eval()
        with torch.inference_mode():
            feature = model(inputs)
            if not isinstance(feature, torch.Tensor) or feature.ndim != 2 or feature.shape != (1, self.linear.in_features):
                raise ValueError("semantic predictor returned an incompatible feature vector")
            logits = self.linear(feature.to(dtype=self.linear.weight.dtype))
            probabilities = logits.softmax(-1)[0]
            index = int(probabilities.argmax())
            score = float(probabilities[index])
        decision = "CANDIDATE" if score >= self.threshold and not input_truncated else "ABSTAIN"
        return {"label": self.labels[index], "score": score, "decision": decision,
                "input_truncated": input_truncated, "advisory_only": True,
                "score_calibration": "uncalibrated"}
