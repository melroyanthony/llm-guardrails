"""Offline tests for the optional ONNX PII name stage."""

from __future__ import annotations

import builtins
import json
import re
from pathlib import Path

import pytest

from llm_guardrails.pii_ml import (
    CONFIG_SHA256,
    ENV_MODEL_PATH,
    MODEL_SHA256,
    TOKENIZER_SHA256,
    align_tokens,
    load_stage,
    person_spans,
    softmax,
    word_bounded,
)
from llm_guardrails.pii_redactor import PIIRedactor, regex_spans
from llm_guardrails.pipeline import GuardrailsPipeline

ROOT = Path(__file__).resolve().parents[1]
NER_CASES = ROOT / "evals" / "v1" / "pii_ner.jsonl"


class _Stage:
    def __init__(self, spans: list[tuple[int, int, str]]) -> None:
        self._spans = spans

    def person_spans(self, text: str) -> list[tuple[int, int, str]]:
        del text
        return list(self._spans)


def _redactor(monkeypatch: pytest.MonkeyPatch, spans: list[tuple[int, int, str]]) -> PIIRedactor:
    monkeypatch.setattr("llm_guardrails.pii_ml.load_stage", lambda path: _Stage(spans))
    monkeypatch.delenv(ENV_MODEL_PATH, raising=False)
    return PIIRedactor(use_ml=True, model_path="preseeded")


def _seed(directory: Path) -> None:
    (directory / "model.onnx").write_bytes(b"not a model")
    (directory / "tokenizer.json").write_bytes(b"not a tokenizer")
    (directory / "config.json").write_bytes(b"not a config")


def test_default_redactor_does_not_import_the_ml_stage(monkeypatch):
    imported: list[str] = []
    real_import = builtins.__import__

    def tracking(name, globals=None, locals=None, fromlist=(), level=0):  # noqa: A002
        if name == "llm_guardrails.pii_ml":
            imported.append(name)
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", tracking)
    redacted, mapping = PIIRedactor().redact("Jane Doe called about the meeting.")
    assert imported == []
    assert mapping == {}
    assert redacted == "Jane Doe called about the meeting."


def test_missing_extra_fails_before_hashing(monkeypatch, tmp_path: Path):
    _seed(tmp_path)
    hashed: list[Path] = []

    def fake_hash(path: Path) -> str:
        hashed.append(path)
        return MODEL_SHA256

    real_import = builtins.__import__

    def blocked(name, globals=None, locals=None, fromlist=(), level=0):  # noqa: A002
        if name == "onnxruntime" or name.startswith("onnxruntime."):
            raise ImportError("No module named 'onnxruntime'")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr("llm_guardrails.pii_ml._sha256_file", fake_hash)
    monkeypatch.setattr(builtins, "__import__", blocked)
    with pytest.raises(ImportError, match=r"ferroguard\[ml\]"):
        PIIRedactor(use_ml=True, model_path=tmp_path)
    assert hashed == []


def test_hash_mismatch_fails_before_session(monkeypatch, tmp_path: Path):
    _seed(tmp_path)

    def fail(*_args, **_kwargs):
        raise AssertionError("session opened")

    monkeypatch.setattr("llm_guardrails.pii_ml._open", fail)
    with pytest.raises(ValueError, match="model.onnx sha256 mismatch"):
        load_stage(tmp_path)


def test_tokenizer_and_config_mismatches_fail_before_session(monkeypatch, tmp_path: Path):
    _seed(tmp_path)
    real_hash = __import__("llm_guardrails.pii_ml", fromlist=["_sha256_file"])._sha256_file

    def model_ok(path: Path) -> str:
        if path.name == "model.onnx":
            return MODEL_SHA256
        return real_hash(path)

    def fail(*_args, **_kwargs):
        raise AssertionError("session opened")

    monkeypatch.setattr("llm_guardrails.pii_ml._sha256_file", model_ok)
    monkeypatch.setattr("llm_guardrails.pii_ml._open", fail)
    with pytest.raises(ValueError, match="tokenizer.json sha256 mismatch"):
        load_stage(tmp_path)

    def model_and_tokenizer_ok(path: Path) -> str:
        if path.name == "model.onnx":
            return MODEL_SHA256
        if path.name == "tokenizer.json":
            return TOKENIZER_SHA256
        return real_hash(path)

    monkeypatch.setattr("llm_guardrails.pii_ml._sha256_file", model_and_tokenizer_ok)
    with pytest.raises(ValueError, match="config.json sha256 mismatch"):
        load_stage(tmp_path)
    assert CONFIG_SHA256


def test_local_directory_loads_without_the_hub(monkeypatch, tmp_path: Path):
    _seed(tmp_path)
    sentinel = object()

    def fake_hash(path: Path) -> str:
        return {
            "model.onnx": MODEL_SHA256,
            "tokenizer.json": TOKENIZER_SHA256,
            "config.json": CONFIG_SHA256,
        }[path.name]

    real_import = builtins.__import__

    def blocked(name, globals=None, locals=None, fromlist=(), level=0):  # noqa: A002
        if name == "huggingface_hub" or name.startswith("huggingface_hub."):
            raise AssertionError("huggingface_hub imported")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr("llm_guardrails.pii_ml._sha256_file", fake_hash)
    monkeypatch.setattr("llm_guardrails.pii_ml._open", lambda *_args: sentinel)
    monkeypatch.setattr(builtins, "__import__", blocked)
    assert load_stage(tmp_path) is sentinel


def test_softmax_is_stable_and_does_not_treat_a_probability_row_as_done():
    numpy = pytest.importorskip("numpy")
    raw = softmax(numpy, numpy.asarray([0.05, 0.95]))
    assert raw[1] == pytest.approx(0.7109, abs=1e-4)
    assert raw[1] != pytest.approx(0.95)
    huge = softmax(numpy, numpy.asarray([1000.0, 1001.0]))
    assert huge.sum() == pytest.approx(1.0)
    assert huge[1] > huge[0]


def test_org_loc_and_misc_are_ignored():
    text = "Acme flew to Lisbon."
    labels = ["B-ORG", "O", "O", "B-LOC", "O"]
    offsets = [(0, 4), (4, 5), (5, 9), (10, 16), (16, 17)]
    assert person_spans(text, labels, offsets) == []


def test_bare_person_name_is_redacted_and_restored(monkeypatch):
    text = "Jane Doe called about the meeting."
    redactor = _redactor(monkeypatch, [(0, 8, "Jane Doe")])
    redacted, mapping = redactor.redact(text)
    assert redacted == "<<NAME_1>> called about the meeting."
    assert mapping == {"<<NAME_1>>": "Jane Doe"}
    assert redactor.restore(redacted, mapping) == text


def test_regex_wins_full_and_partial_overlap(monkeypatch):
    text = "Contact alice@example.com today."
    start = text.index("alice@example.com")
    end = start + len("alice@example.com")
    full = _redactor(monkeypatch, [(start, end, "alice@example.com")])
    redacted, mapping = full.redact(text)
    assert redacted == "Contact <<EMAIL_1>> today."
    assert mapping == {"<<EMAIL_1>>": "alice@example.com"}

    partial = _redactor(monkeypatch, [(start, start + 5, "alice")])
    redacted, mapping = partial.redact(text)
    assert redacted == "Contact <<EMAIL_1>> today."
    assert "NAME" not in "".join(mapping)


def test_name_counter_continues_past_regex_names(monkeypatch):
    text = "The patient name is Jane Doe. John Smith called."
    john = text.index("John Smith")
    redactor = _redactor(monkeypatch, [(john, john + len("John Smith"), "John Smith")])
    redacted, mapping = redactor.redact(text)
    assert mapping["<<NAME_1>>"] == "Jane Doe"
    assert mapping["<<NAME_2>>"] == "John Smith"
    assert "<<NAME_1>>" in redacted and "<<NAME_2>>" in redacted
    assert redactor.restore(redacted, mapping) == text


def test_unicode_text_keeps_character_offsets(monkeypatch):
    text = "Ο ασθενής Jane Doe έφυγε."
    start = text.index("Jane Doe")
    redactor = _redactor(monkeypatch, [(start, start + len("Jane Doe"), "Jane Doe")])
    redacted, mapping = redactor.redact(text)
    assert redacted == "Ο ασθενής <<NAME_1>> έφυγε."
    assert redactor.restore(redacted, mapping) == text


@pytest.mark.parametrize(
    "prefix",
    ["Ο ασθενής ", "患者 ", "🙂 ", "café "],
)
def test_multibyte_regex_spans_use_character_indices(prefix: str):
    text = f"{prefix}alice@example.com"
    spans = regex_spans(text)
    start = text.index("alice@example.com")
    assert spans == [(start, start + len("alice@example.com"), "EMAIL", "alice@example.com")]
    assert text[spans[0][0] : spans[0][1]] == "alice@example.com"
    byte_start = len(prefix.encode("utf-8"))
    if byte_start != start:
        assert spans[0][0] != byte_start


@pytest.mark.parametrize(
    "prefix",
    ["Ο ασθενής ", "患者 ", "🙂 ", "café "],
)
def test_multibyte_regex_wins_overlap_and_keeps_adjacent_ner(monkeypatch, prefix: str):
    text = f"{prefix}Contact alice@example.com and Jane Doe."
    email_start = text.index("alice@example.com")
    email_end = email_start + len("alice@example.com")
    jane_start = text.index("Jane Doe")
    jane_end = jane_start + len("Jane Doe")
    redactor = _redactor(
        monkeypatch,
        [
            (email_start, email_end, "alice@example.com"),
            (email_start, email_start + 5, "alice"),
            (jane_start, jane_end, "Jane Doe"),
        ],
    )
    redacted, mapping = redactor.redact(text)
    assert mapping["<<EMAIL_1>>"] == "alice@example.com"
    assert mapping["<<NAME_1>>"] == "Jane Doe"
    assert "alice@example.com" not in redacted
    assert "Jane Doe" not in redacted
    assert redacted.startswith(prefix)
    assert redactor.restore(redacted, mapping) == text


@pytest.mark.parametrize(
    "prefix",
    ["Ο ασθενής ", "患者 ", "🙂 ", "café "],
)
def test_multibyte_regex_only_round_trip(prefix: str):
    text = f"{prefix}Email alice@example.com."
    redactor = PIIRedactor()
    redacted, mapping = redactor.redact(text)
    assert mapping == {"<<EMAIL_1>>": "alice@example.com"}
    assert redacted == f"{prefix}Email <<EMAIL_1>>."
    assert redactor.restore(redacted, mapping) == text


def test_repeated_names_reuse_one_placeholder(monkeypatch):
    text = "Jane Doe met Jane Doe."
    first = text.index("Jane Doe")
    second = text.index("Jane Doe", first + 1)
    redactor = _redactor(
        monkeypatch,
        [(first, first + 8, "Jane Doe"), (second, second + 8, "Jane Doe")],
    )
    redacted, mapping = redactor.redact(text)
    assert redacted == "<<NAME_1>> met <<NAME_1>>."
    assert mapping == {"<<NAME_1>>": "Jane Doe"}
    assert redactor.restore(redacted, mapping) == text


def test_adjacent_ner_spans_and_overlapping_ner_spans(monkeypatch):
    text = "Jane Doe John Smith arrived."
    redactor = _redactor(
        monkeypatch,
        [(0, 8, "Jane Doe"), (9, 19, "John Smith"), (5, 12, "Doe John")],
    )
    redacted, mapping = redactor.redact(text)
    assert redacted == "<<NAME_1>> <<NAME_2>> arrived."
    assert mapping["<<NAME_1>>"] == "Jane Doe"
    assert mapping["<<NAME_2>>"] == "John Smith"
    assert redactor.restore(redacted, mapping) == text


def test_mid_word_fragments_are_rejected():
    text = "The team met Jane and then Doe, in that order."
    tokens = ["The", "team", "met", "Jane", "and", "then", "Do", "##e"]
    offsets = align_tokens(text, tokens)
    assert offsets[6] == (text.index("Doe"), text.index("Doe") + 2)
    assert offsets[7] == (text.index("Doe") + 2, text.index("Doe") + 3)
    assert not word_bounded(text, offsets[6][0], offsets[6][1])
    labels = ["O", "O", "O", "B-PER", "O", "O", "B-PER", "B-PER"]
    spans = person_spans(text, labels, offsets)
    assert spans == [
        (text.index("Jane"), text.index("Jane") + 4, "Jane"),
        (text.index("Doe"), text.index("Doe") + 3, "Doe"),
    ]
    merged = person_spans(
        text,
        ["O", "O", "O", "B-PER", "O", "O", "B-PER", "I-PER"],
        offsets,
    )
    assert tuple(span[2] for span in merged if span[2] != "Jane") == ("Doe",)


def test_align_tokens_recovers_after_unk_before_a_name():
    greek = "Ο ασθενής Jane Doe έφυγε."
    greek_tokens = ["[UNK]", "[UNK]", "Jane", "Doe", "[UNK]"]
    greek_offsets = align_tokens(greek, greek_tokens)
    assert greek_offsets[2] == (greek.index("Jane"), greek.index("Jane") + 4)
    assert greek_offsets[3] == (greek.index("Doe"), greek.index("Doe") + 3)
    greek_spans = person_spans(
        greek,
        ["O", "O", "B-PER", "I-PER", "O"],
        greek_offsets,
    )
    assert greek_spans == [(greek.index("Jane"), greek.index("Doe") + 3, "Jane Doe")]

    prefixed = "🙂 李 Jane Doe"
    prefixed_offsets = align_tokens(prefixed, ["[UNK]", "[UNK]", "Jane", "Doe"])
    prefixed_spans = person_spans(prefixed, ["O", "O", "B-PER", "I-PER"], prefixed_offsets)
    assert prefixed_spans == [(prefixed.index("Jane"), prefixed.index("Doe") + 3, "Jane Doe")]


def test_align_tokens_recovers_after_normalized_and_curly_quote_tokens():
    accented = "café Jane Doe"
    accented_offsets = align_tokens(accented, ["cafe", "Jane", "Doe"])
    assert accented_offsets[0] is None
    accented_spans = person_spans(accented, ["O", "B-PER", "I-PER"], accented_offsets)
    assert accented_spans == [(accented.index("Jane"), accented.index("Doe") + 3, "Jane Doe")]

    quoted = "“Hello” Jane Doe"
    quoted_offsets = align_tokens(quoted, ['"', "Hello", '"', "Jane", "Doe"])
    assert quoted_offsets[0] is None
    quoted_spans = person_spans(quoted, ["O", "O", "O", "B-PER", "I-PER"], quoted_offsets)
    assert quoted_spans == [(quoted.index("Jane"), quoted.index("Doe") + 3, "Jane Doe")]


def test_continuation_tokens_do_not_jump_a_gap():
    text = "Jane Doe"
    offsets = align_tokens(text, ["Jane", "##Doe"])
    assert offsets[0] == (0, 4)
    assert offsets[1] is None
    assert person_spans(text, ["B-PER", "I-PER"], offsets) == [(0, 4, "Jane")]


def test_wordpiece_b_per_continuation_aggregates_rajan():
    text = "Rajan"
    offsets = align_tokens(text, ["Raja", "##n"])
    assert person_spans(text, ["B-PER", "B-PER"], offsets) == [(0, 5, "Rajan")]


def test_wordpiece_o_continuation_aggregates_rajan():
    text = "Rajan"
    offsets = align_tokens(text, ["Raja", "##n"])
    assert person_spans(text, ["B-PER", "O"], offsets) == [(0, 5, "Rajan")]


def test_wordpiece_i_per_continuation_aggregates_rajan():
    text = "Rajan"
    offsets = align_tokens(text, ["Raja", "##n"])
    assert person_spans(text, ["B-PER", "I-PER"], offsets) == [(0, 5, "Rajan")]


@pytest.mark.parametrize("tail", [".", ",", "'s"])
def test_wordpiece_name_does_not_absorb_trailing_punctuation(tail: str):
    text = "Rajan" + tail
    tokens = ["Raja", "##n", *list(tail)]
    labels = ["B-PER", "B-PER", *(["O"] * len(tail))]
    offsets = align_tokens(text, tokens)
    assert person_spans(text, labels, offsets) == [(0, 5, "Rajan")]


def test_multiword_subword_name_keeps_both_words_and_stops_at_punctuation():
    text = "Rajan Kumar."
    tokens = ["Raja", "##n", "Ku", "##mar", "."]
    offsets = align_tokens(text, tokens)
    labels = ["B-PER", "B-PER", "I-PER", "O", "O"]
    assert person_spans(text, labels, offsets) == [(0, 11, "Rajan Kumar")]


@pytest.mark.parametrize(
    ("text", "tokens"),
    [
        ("Jean-Luc", ["Jean", "-", "Luc"]),
        ("O'Brien", ["O", "'", "Brien"]),
    ],
)
def test_i_per_keeps_internal_hyphen_and_apostrophe(text: str, tokens: list[str]):
    offsets = align_tokens(text, tokens)
    labels = ["B-PER", "I-PER", "I-PER"]
    assert person_spans(text, labels, offsets) == [(0, len(text), text)]


def test_non_word_b_per_does_not_merge_a_following_o_word():
    text = "(Rajan"
    offsets = align_tokens(text, ["(", "Rajan"])
    assert person_spans(text, ["B-PER", "O"], offsets) == []


def test_non_per_subword_label_does_not_continue_a_person_span():
    text = "Rajan"
    offsets = align_tokens(text, ["Raja", "##n"])
    assert person_spans(text, ["B-PER", "B-ORG"], offsets) == []
    assert person_spans(text, ["B-PER", "I-LOC"], offsets) == []


def _subword_person_spans(text: str) -> list[tuple[int, int, str]]:
    pieces = {
        "Rajan": (["Raja", "##n"], ["B-PER", "B-PER"]),
        "Kumar": (["Ku", "##mar"], ["I-PER", "O"]),
    }
    tokens: list[str] = []
    labels: list[str] = []
    for match in re.finditer(r"Rajan|Kumar|\w+|[^\w\s]|\s+", text):
        word = match.group()
        if word in pieces:
            name_tokens, name_labels = pieces[word]
            tokens.extend(name_tokens)
            labels.extend(name_labels)
            continue
        if word.isspace():
            continue
        tokens.append(word)
        labels.append("O")
    return person_spans(text, labels, align_tokens(text, tokens))


def _ml_pipeline(monkeypatch: pytest.MonkeyPatch) -> GuardrailsPipeline:
    class _Stage:
        model = "fake"

        def score(self, text: str) -> float:
            del text
            return 0.0

        def person_spans(self, text: str) -> list[tuple[int, int, str]]:
            return _subword_person_spans(text)

    monkeypatch.setattr("llm_guardrails.injection_ml.load_stage", lambda path: _Stage())
    monkeypatch.setattr("llm_guardrails.pii_ml.load_stage", lambda path: _Stage())
    monkeypatch.delenv("FERROGUARD_INJECTION_MODEL", raising=False)
    monkeypatch.delenv(ENV_MODEL_PATH, raising=False)
    return GuardrailsPipeline(
        use_ml=True,
        redact_output=True,
        injection_model_path="deberta-dir",
        pii_model_path="distilbert-dir",
    )


def _stream_blob(events: list) -> str:
    parts: list[str] = []
    for event in events:
        parts.append(event.chunk)
        parts.append(event.text)
        for result in event.results:
            parts.append(result.text)
    return "".join(parts)


def test_pipeline_redacts_subword_name_on_input(monkeypatch: pytest.MonkeyPatch):
    pipeline = _ml_pipeline(monkeypatch)
    result = pipeline.pre_process("Please call Rajan today.")
    assert "Rajan" not in result.sanitised_text
    assert "Rajan" in result.pii_mapping.values()


@pytest.mark.parametrize("mode", ["detect", "holdback"])
def test_pipeline_stream_matches_post_process_for_subword_name(
    monkeypatch: pytest.MonkeyPatch, mode: str
):
    pipeline = _ml_pipeline(monkeypatch)
    text = "Please call Rajan today."
    expected = pipeline.post_process(text).final_text
    assert "Rajan" not in expected
    events = list(pipeline.stream_output(list(text), mode=mode))
    blob = _stream_blob(events)
    assert "Rajan" not in blob
    assert events[-1].text == expected
    assert "".join(event.chunk for event in events) == expected


def test_regex_replica_matches_the_rust_redactor():
    rows = []
    for line in (ROOT / "evals" / "v1" / "cases.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row.get("guard") == "pii":
            rows.append(row)
    assert len(rows) == 19
    redactor = PIIRedactor()
    for row in rows:
        rust_text, rust_map = redactor.redact(row["text"])
        spans = regex_spans(row["text"])
        assert set(rust_map.values()) == {matched for _s, _e, _label, matched in spans}
        assert bool(rust_map) == bool(spans)
        assert rust_text  # the replica is checked by values, not by placeholder order


def test_ner_eval_file_is_separate_and_regex_misses_bare_names():
    rows = [
        json.loads(line)
        for line in NER_CASES.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    ids = [row["id"] for row in rows]
    assert ids == sorted(ids)
    assert len(ids) == len(set(ids))
    assert all(row["guard"] == "pii" for row in rows)
    redactor = PIIRedactor()
    for row in rows:
        _redacted, mapping = redactor.redact(row["text"])
        if row["label"]:
            assert mapping == {}
        else:
            assert mapping == {}
    cases = (ROOT / "evals" / "v1" / "cases.jsonl").read_text(encoding="utf-8")
    assert "pii-ner-" not in cases
