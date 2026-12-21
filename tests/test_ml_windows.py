"""Sliding windows for the optional ONNX stages, without downloading weights."""

from __future__ import annotations

import builtins

import pytest

from llm_guardrails._ml_windows import (
    MAX_LENGTH,
    MAX_WINDOWS,
    WINDOW_BATCH,
    WINDOW_STRIDE,
    content_windows,
)
from llm_guardrails.guards import GuardRegistry
from llm_guardrails.injection_ml import OnnxInjectionStage
from llm_guardrails.pii_ml import OnnxNameStage, merge_person_spans
from llm_guardrails.pipeline import GuardrailsPipeline

np = pytest.importorskip("numpy")


def test_windows_overlap_and_keep_the_tail():
    count = 800
    windows = content_windows(count)
    room = MAX_LENGTH - 2
    assert windows[0] == (0, room)
    assert len(windows) > 1
    assert windows[-1][1] == count
    assert windows[1][0] == room - WINDOW_STRIDE
    assert windows[0][1] - windows[1][0] == WINDOW_STRIDE
    assert all(end - start <= room for start, end in windows)


def test_window_count_is_bounded():
    with pytest.raises(RuntimeError, match=str(MAX_WINDOWS)):
        content_windows(20_000)


def test_merge_keeps_the_longer_span_and_drops_the_fragment():
    merged = merge_person_spans(
        [
            (0, 4, "Jane"),
            (0, 8, "Jane Doe"),
            (5, 8, "Doe"),
            (0, 8, "Jane Doe"),
        ]
    )
    assert merged == [(0, 8, "Jane Doe")]


class _Ids:
    def __init__(self, ids: list[int]) -> None:
        self.ids = ids


class _WordTokenizer:
    def __init__(self, words: list[str]) -> None:
        self.words = words

    def encode(self, text: str, add_special_tokens: bool = True, truncation: object = None) -> _Ids:
        del text, truncation
        ids = list(range(1, len(self.words) + 1))
        if add_special_tokens:
            ids = [101, *ids, 102]
        return _Ids(ids)

    def tokenize(
        self, text: str, add_special_tokens: bool = True, truncation: object = None
    ) -> list[str]:
        del text, truncation
        if add_special_tokens:
            return ["[CLS]", *self.words, "[SEP]"]
        return list(self.words)

    def token_to_id(self, token: str) -> int | None:
        return {"[CLS]": 101, "[SEP]": 102, "[PAD]": 0}.get(token)


def test_injection_scores_the_tail_past_512_tokens():
    words = [f"w{index}" for index in range(600)]
    tail = len(words)
    text = " ".join(words)
    seen: list[int] = []

    class Session:
        def run(self, _names: object, feeds: dict) -> list:
            ids = feeds["input_ids"]
            assert ids.shape[0] <= WINDOW_BATCH
            rows = ids.tolist()
            seen.append(len(rows))
            logits = np.zeros((len(rows), 2))
            for index, row in enumerate(rows):
                logits[index, 1] = 6.0 if tail in row else -6.0
            return [logits]

    stage = OnnxInjectionStage(Session(), _WordTokenizer(words), np)
    score = stage.score(text)
    assert score > 0.9
    assert sum(seen) > 1
    assert max(seen) <= WINDOW_BATCH


def test_pii_merges_a_name_split_across_a_window_boundary():
    words = [f"w{index}" for index in range(509)] + ["Jane", "Doe"]
    text = " ".join(words)
    jane_id = 510
    doe_id = 511

    class Session:
        def run(self, _names: object, feeds: dict) -> list:
            ids = feeds["input_ids"]
            batch, width = ids.shape
            assert batch <= WINDOW_BATCH
            logits = np.zeros((batch, width, 3))
            for index, row in enumerate(ids.tolist()):
                for position, token_id in enumerate(row):
                    if token_id == jane_id and doe_id in row:
                        logits[index, position, 1] = 8.0
                    elif token_id == doe_id and jane_id in row:
                        logits[index, position, 2] = 8.0
                    elif token_id in {jane_id, doe_id}:
                        logits[index, position, 1] = 8.0
                    else:
                        logits[index, position, 0] = 8.0
            return [logits]

    stage = OnnxNameStage(
        Session(),
        _WordTokenizer(words),
        np,
        {0: "O", 1: "B-PER", 2: "I-PER"},
    )
    spans = stage.person_spans(text)
    assert spans == [(text.index("Jane"), text.index("Doe") + 3, "Jane Doe")]


def test_pipeline_use_ml_passes_separate_model_paths(monkeypatch: pytest.MonkeyPatch):
    seen: dict[str, object] = {}

    class _Stage:
        model = "fake"

        def score(self, text: str) -> float:
            del text
            return 0.0

        def person_spans(self, text: str) -> list[tuple[int, int, str]]:
            del text
            return []

    def fake_injection(path: object) -> _Stage:
        seen["injection"] = path
        return _Stage()

    def fake_pii(path: object) -> _Stage:
        seen["pii"] = path
        return _Stage()

    monkeypatch.setattr("llm_guardrails.injection_ml.load_stage", fake_injection)
    monkeypatch.setattr("llm_guardrails.pii_ml.load_stage", fake_pii)
    monkeypatch.delenv("FERROGUARD_INJECTION_MODEL", raising=False)
    monkeypatch.delenv("FERROGUARD_PII_MODEL", raising=False)
    pipeline = GuardrailsPipeline(
        use_ml=True,
        injection_model_path="deberta-dir",
        pii_model_path="distilbert-dir",
    )
    assert seen == {"injection": "deberta-dir", "pii": "distilbert-dir"}
    injection = pipeline.registry.get("injection")
    pii = pipeline.registry.get("pii")
    assert injection._detector.use_ml is True
    assert pii._redactor.use_ml is True
    assert pipeline.pre_process("What is the capital of France?").blocked is False


def test_default_pipeline_does_not_import_the_ml_modules(monkeypatch: pytest.MonkeyPatch):
    imported: list[str] = []
    real_import = builtins.__import__

    def tracking(name, globals=None, locals=None, fromlist=(), level=0):  # noqa: A002
        if name in {"llm_guardrails.injection_ml", "llm_guardrails.pii_ml"}:
            imported.append(name)
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", tracking)
    pipeline = GuardrailsPipeline()
    assert imported == []
    assert pipeline.use_ml is False
    assert GuardRegistry.builtins().names() == [
        "pii",
        "injection",
        "output_validation",
        "bias",
        "pii_restore",
    ]


def test_model_paths_require_use_ml_and_do_not_apply_to_a_custom_registry():
    with pytest.raises(ValueError, match="use_ml"):
        GuardrailsPipeline(injection_model_path="deberta-dir")
    with pytest.raises(ValueError, match="use_ml"):
        GuardRegistry.builtins(pii_model_path="distilbert-dir")
    with pytest.raises(ValueError, match="registry"):
        GuardrailsPipeline(use_ml=True, registry=GuardRegistry())
