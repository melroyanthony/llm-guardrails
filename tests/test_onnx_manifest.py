"""Pinned ONNX manifests fail closed, and default loaders stay unchanged."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from llm_guardrails.injection_detector import InjectionDetector
from llm_guardrails.onnx_manifest import (
    OnnxModelManifest,
    OnnxModelSpec,
    load_manifest_stage,
    resolve_special_ids,
    verify_model_spec,
)
from llm_guardrails.pii_redactor import PIIRedactor


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _spec(directory: Path, task: str = "injection") -> OnnxModelSpec:
    model = directory / "model.onnx"
    tokenizer = directory / "tokenizer.json"
    model.write_bytes(b"model-bytes")
    tokenizer.write_bytes(b"tokenizer-bytes")
    config_sha = None
    config_file = None
    if task == "pii":
        config = directory / "config.json"
        config.write_text('{"id2label": {"1": "B-PER", "2": "I-PER"}}', encoding="utf-8")
        config_sha = _digest(config)
        config_file = "config.json"
    return OnnxModelSpec(
        name="local-guard",
        task=task,
        directory=directory,
        model_sha256=_digest(model),
        tokenizer_sha256=_digest(tokenizer),
        config_sha256=config_sha,
        config_file=config_file,
    )


def test_verified_manifest_loads_through_the_existing_stage(tmp_path, monkeypatch):
    spec = _spec(tmp_path)
    manifest = OnnxModelManifest()
    manifest.register(spec)
    opened: list[str] = []

    def fake_open(model, tokenizer, loaded):
        opened.append(loaded.name)
        return loaded.name

    monkeypatch.setattr("llm_guardrails.injection_ml.open_verified_stage", fake_open)
    assert load_manifest_stage(manifest.get("local-guard")) == "local-guard"
    assert opened == ["local-guard"]
    verify_model_spec(spec)


def test_sha256_mismatch_is_rejected(tmp_path):
    spec = _spec(tmp_path)
    bad = OnnxModelSpec(
        name=spec.name,
        task=spec.task,
        directory=spec.directory,
        model_sha256="0" * 64,
        tokenizer_sha256=spec.tokenizer_sha256,
    )
    with pytest.raises(ValueError, match="sha256 mismatch"):
        verify_model_spec(bad)


def test_malformed_digest_is_rejected(tmp_path):
    spec = _spec(tmp_path)
    bad = OnnxModelSpec(
        name=spec.name,
        task=spec.task,
        directory=spec.directory,
        model_sha256="not-a-digest",
        tokenizer_sha256=spec.tokenizer_sha256,
    )
    with pytest.raises(ValueError, match="64-character"):
        verify_model_spec(bad)


def test_missing_file_is_rejected(tmp_path):
    spec = _spec(tmp_path)
    (tmp_path / "model.onnx").unlink()
    with pytest.raises(FileNotFoundError, match="missing"):
        verify_model_spec(spec)


def test_unknown_task_is_rejected(tmp_path):
    spec = _spec(tmp_path)
    bad = OnnxModelSpec(
        name=spec.name,
        task="summarize",
        directory=spec.directory,
        model_sha256=spec.model_sha256,
        tokenizer_sha256=spec.tokenizer_sha256,
    )
    with pytest.raises(ValueError, match="unsupported ONNX task"):
        verify_model_spec(bad)


def test_non_bert_special_tokens_resolve_from_the_manifest():
    class Tokenizer:
        def token_to_id(self, token: str) -> int | None:
            return {"<s>": 0, "</s>": 2, "<pad>": 1}.get(token)

    start, end = "<s>", "</s>"
    assert resolve_special_ids(Tokenizer(), cls_token=start, sep_token=end) == (0, 2)
    assert resolve_special_ids(Tokenizer()) == (0, 2)


def test_model_file_cannot_escape_the_model_directory(tmp_path):
    spec = _spec(tmp_path)
    escaped = OnnxModelSpec(
        name=spec.name,
        task=spec.task,
        directory=spec.directory,
        model_sha256=spec.model_sha256,
        tokenizer_sha256=spec.tokenizer_sha256,
        model_file="../escape.onnx",
    )
    with pytest.raises(ValueError, match="inside the model directory"):
        verify_model_spec(escaped)


def test_absolute_model_file_is_rejected(tmp_path):
    spec = _spec(tmp_path)
    absolute = OnnxModelSpec(
        name=spec.name,
        task=spec.task,
        directory=spec.directory,
        model_sha256=spec.model_sha256,
        tokenizer_sha256=spec.tokenizer_sha256,
        model_file="/etc/hosts",
    )
    with pytest.raises(ValueError, match="relative path"):
        verify_model_spec(absolute)


def test_config_file_without_a_digest_is_rejected(tmp_path):
    spec = _spec(tmp_path)
    unpaired = OnnxModelSpec(
        name=spec.name,
        task=spec.task,
        directory=spec.directory,
        model_sha256=spec.model_sha256,
        tokenizer_sha256=spec.tokenizer_sha256,
        config_file="config.json",
    )
    with pytest.raises(ValueError, match="config_file requires config_sha256"):
        verify_model_spec(unpaired)


def test_injection_config_digest_verifies_config_json(tmp_path):
    spec = _spec(tmp_path)
    config = tmp_path / "config.json"
    config.write_text("{}", encoding="utf-8")
    pinned = OnnxModelSpec(
        name=spec.name,
        task="injection",
        directory=spec.directory,
        model_sha256=spec.model_sha256,
        tokenizer_sha256=spec.tokenizer_sha256,
        config_sha256=_digest(config),
    )
    _model, _tokenizer, verified = verify_model_spec(pinned)
    assert verified == config.resolve()

    config.unlink()
    with pytest.raises(FileNotFoundError, match="missing"):
        verify_model_spec(pinned)

    config.write_text('{"changed": true}', encoding="utf-8")
    with pytest.raises(ValueError, match="sha256 mismatch"):
        verify_model_spec(pinned)


def test_default_detectors_do_not_load_a_manifest():
    assert InjectionDetector().use_ml is False
    assert PIIRedactor().use_ml is False
