import hashlib
import json

import pytest

torch = pytest.importorskip("torch")
from safetensors.torch import save_file

from li.os_route_head import OSRouteHead
from scripts.train_os_route_head import build_training_rows
from scripts.benchmark_os_controller import CASES


ENCODER_SHA256 = "a" * 64
LABELS = ["apps", "autofill", "diagnose", "documents", "intent", "refuse", "system"]


class TinyTokenizer:
    def __call__(self, text, context="", *, truncation, max_length=None, return_tensors=None, padding=None):
        token_count = len((text + " " + context).split()) + 1
        if not truncation:
            return {"input_ids": list(range(token_count))}
        return {"input_ids": torch.tensor([[float(token_count), 1.0, 0.0]]),
                "attention_mask": torch.ones((1, 3), dtype=torch.long)}


class TinyPooledEncoder:
    def eval(self):
        return self

    def __call__(self, inputs):
        return inputs["input_ids"]


class TinyPredictor:
    def __init__(self, encoder_sha=ENCODER_SHA256):
        self.tokenizer = TinyTokenizer()
        self.model = TinyPooledEncoder()
        self.config = {"length": 96}
        self.assets = type("Assets", (), {"data": {"components": {"semantic": {
            "files": {"model.safetensors": encoder_sha}}}}})()


def _write_head(tmp_path, *, weights=None, encoder_sha=ENCODER_SHA256, threshold=0.0):
    if weights is None:
        weights = {"weight": torch.zeros((len(LABELS), 3)),
                   "bias": torch.zeros(len(LABELS))}
        weights["weight"][LABELS.index("system"), 0] = 2.0
    artifact = tmp_path / "route_head.safetensors"
    save_file({key: value.contiguous() for key, value in weights.items()}, str(artifact))
    manifest = {"schema": "herizon-os-route-head-v1", "labels": LABELS,
                "encoder_sha256": encoder_sha, "weight_file": artifact.name,
                "weight_sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
                "feature_dimension": 3, "max_length": 96,
                "decision_threshold": threshold, "score_calibration": "uncalibrated",
                "advisory_only": True}
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def test_predictor_returns_advisory_top_route_and_score_from_frozen_features(tmp_path):
    head = OSRouteHead(TinyPredictor(), _write_head(tmp_path))
    result = head.predict("How much memory is available?")
    assert result["label"] == "system"
    assert result["score"] > 0.0
    assert result["decision"] == "CANDIDATE"
    assert result["input_truncated"] is False
    assert result["advisory_only"] is True


def test_runtime_accepts_predictor_exposing_its_verified_encoder_digest(tmp_path):
    predictor = TinyPredictor()
    predictor.encoder_sha256 = ENCODER_SHA256
    del predictor.assets
    head = OSRouteHead(predictor, _write_head(tmp_path))
    assert head.predict("How much memory is available?")["label"] == "system"


def test_predictor_refuses_head_from_different_semantic_encoder(tmp_path):
    manifest = _write_head(tmp_path)
    with pytest.raises(ValueError, match="encoder digest"):
        OSRouteHead(TinyPredictor("b" * 64), manifest)


def test_predictor_detects_tampered_route_head_weights(tmp_path):
    manifest = _write_head(tmp_path)
    (tmp_path / "route_head.safetensors").write_bytes(b"changed")
    with pytest.raises(ValueError, match="weight digest"):
        OSRouteHead(TinyPredictor(), manifest)


def test_predictor_abstains_when_top_score_does_not_reach_manifest_threshold(tmp_path):
    head = OSRouteHead(TinyPredictor(), _write_head(tmp_path, threshold=0.99999))
    result = head.predict("What is the system status?")
    assert result["decision"] == "ABSTAIN"
    assert result["label"] in LABELS


def test_predictor_rejects_oversized_input_before_encoder_call(tmp_path):
    head = OSRouteHead(TinyPredictor(), _write_head(tmp_path))
    with pytest.raises(ValueError, match="input bound"):
        head.predict("x" * 4097)


def test_predictor_abstains_when_mean_pooled_input_was_truncated(tmp_path):
    head = OSRouteHead(TinyPredictor(), _write_head(tmp_path, threshold=0.0))
    result = head.predict(" ".join(["status"] * 120))
    assert result["input_truncated"] is True
    assert result["decision"] == "ABSTAIN"


def test_training_rows_are_balanced_group_split_and_include_dev_cases_only_in_train():
    rows = build_training_rows(CASES)
    synthetic = [row for row in rows if row["source"] == "synthetic"]
    development = [row for row in rows if row["source"] == "development_case"]
    assert len(synthetic) >= 1400
    assert len(development) == 84
    assert all(row["split"] == "train" for row in development)
    assert {route: sum(row["label"] == route for row in synthetic)
            for route in LABELS} == {route: 240 for route in LABELS}
    groups = {}
    for row in synthetic:
        assert row["group"] not in groups or groups[row["group"]] == row["split"]
        groups[row["group"]] = row["split"]


def test_training_generator_fails_closed_if_reserved_eval_text_enters_train_data():
    rows = build_training_rows(CASES)
    reserved = {next(row["text"] for row in rows if row["source"] == "synthetic")}
    with pytest.raises(ValueError, match="reserved evaluation"):
        build_training_rows(CASES, excluded_queries=reserved)
