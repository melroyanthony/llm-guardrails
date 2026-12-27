"""Optional local ONNX person-name stage for PII redaction.

Imported only when ``PIIRedactor(use_ml=True)`` is constructed. The base
install does not import this module. A local directory is hashed and loaded
with no Hugging Face call. The hub is imported only for the download path,
after the runtime extra is present, and the download is hashed before a
session exists.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from llm_guardrails._ml_windows import MAX_LENGTH, WINDOW_BATCH, batched, content_windows
from llm_guardrails.onnx_manifest import (
    OnnxModelSpec,
    resolve_pad_id,
    resolve_special_ids,
    sha256_file,
)

MODEL_REPO = "dslim/distilbert-NER"
MODEL_REVISION = "dfa2838a127384aabb82ed7719e16dab84c42a2a"
MODEL_SHA256 = "4440f9fc64cd28ac75d83a38d89716f25947799640cd0e5f1f9f6e57b9c14160"
TOKENIZER_SHA256 = "cb26b43c98e8266ae3e99c2a583cf8315d73b33a17e6b20b4df7ff1f22392d34"
CONFIG_SHA256 = "8f9f01d47f61087197f9fa85185d4a7a6248333c15af1b221aa5e8b9b76462b5"
ENV_MODEL_PATH = "FERROGUARD_PII_MODEL"
_MISSING_EXTRA = (
    "The ONNX PII name stage needs the optional ml extra. "
    "Install it with: pip install 'ferroguard[ml]'"
)
_SPECIAL = frozenset({"[CLS]", "[SEP]", "[PAD]", "[UNK]", "[MASK]"})


class OnnxNameStage:
    """One single-thread ONNX session. ``person_spans`` holds the session lock."""

    def __init__(
        self,
        session: Any,
        tokenizer: Any,
        numpy_module: Any,
        id2label: dict[int, str],
        *,
        model: str = MODEL_REPO,
        cls_token: str | None = None,
        sep_token: str | None = None,
        pad_token: str | None = None,
    ) -> None:
        """Keep a compiled tokenizer, the label map, and a locked session."""
        self.model = model
        self._session = session
        self._tokenizer = tokenizer
        self._np = numpy_module
        self._id2label = id2label
        self._cls_token = cls_token
        self._sep_token = sep_token
        self._pad_token = pad_token
        self._lock = threading.Lock()

    def person_spans(self, text: str) -> list[tuple[int, int, str]]:
        """Return word-bounded ``PER`` spans as ``(start, end, text)``.

        Text that fits in ``MAX_LENGTH`` is one window. Longer text is cut
        into overlapping token windows. Spans that overlap a window boundary
        keep the longer span and drop the clipped fragment.
        """
        ids, tokens = _content_encoding(self._tokenizer, text)
        if len(ids) <= MAX_LENGTH - 2:
            return self._spans_one(text)
        offsets = align_tokens(text, tokens)
        if len(offsets) != len(tokens):
            raise RuntimeError("ONNX PII tokenizer produced a mismatched token count")
        cls_id, sep_id = resolve_special_ids(
            self._tokenizer, cls_token=self._cls_token, sep_token=self._sep_token
        )
        windows = content_windows(len(ids))
        rows = [[cls_id, *ids[start:end], sep_id] for start, end in windows]
        found: list[tuple[int, int, str]] = []
        cursor = 0
        for batch in batched(rows, WINDOW_BATCH):
            meta = windows[cursor : cursor + len(batch)]
            cursor += len(batch)
            for (start, end), logits in zip(meta, self._run_batch(batch), strict=True):
                labels = _labels_from_logits(self._np, logits, self._id2label)
                window_offsets: list[tuple[int, int] | None] = [None, *offsets[start:end], None]
                if len(labels) != len(window_offsets):
                    raise RuntimeError("ONNX PII logits do not match the window tokens")
                found.extend(person_spans(text, labels, window_offsets))
        return merge_person_spans(found)

    def _spans_one(self, text: str) -> list[tuple[int, int, str]]:
        tokens = list(self._tokenizer.tokenize(text))
        encoded = self._tokenizer.encode(text)
        if len(tokens) != len(encoded.ids):
            raise RuntimeError("ONNX PII tokenizer produced a mismatched token count")
        logits = self._run_batch([list(encoded.ids)])[0]
        labels = _labels_from_logits(self._np, logits, self._id2label)
        offsets = align_tokens(text, tokens)
        return person_spans(text, labels, offsets)

    def _run_batch(self, rows: list[list[int]]) -> list[Any]:
        np = self._np
        width = max(len(row) for row in rows)
        arr = np.zeros((len(rows), width), dtype=np.int64)
        mask = np.zeros((len(rows), width), dtype=np.int64)
        pad_id = resolve_pad_id(self._tokenizer, self._pad_token)
        for index, row in enumerate(rows):
            arr[index, : len(row)] = row
            mask[index, : len(row)] = 1
            if len(row) < width:
                arr[index, len(row) :] = pad_id
        with self._lock:
            logits = self._session.run(None, {"input_ids": arr, "attention_mask": mask})[0]
        values = np.asarray(logits)
        if values.ndim == 2:
            values = values[None, :, :]
        if values.ndim != 3 or values.shape[0] != len(rows):
            raise RuntimeError("ONNX PII logits must be one token-by-label matrix per window")
        return [values[index, : len(rows[index])] for index in range(len(rows))]


def load_stage(model_path: str | os.PathLike[str] | None) -> OnnxNameStage:
    """Load the pinned model from ``model_path``, the env directory, or the hub."""
    if model_path is not None:
        if str(model_path).strip() == "":
            raise ValueError("model_path must be a directory that contains the pinned ONNX model")
        return _load_local(Path(model_path))
    configured = os.environ.get(ENV_MODEL_PATH)
    if configured is not None:
        if configured.strip() == "":
            raise ValueError(
                f"{ENV_MODEL_PATH} must be a directory that contains the pinned ONNX model"
            )
        return _load_local(Path(configured))
    return _load_remote()


def _load_local(directory: Path) -> OnnxNameStage:
    model, tokenizer, config = _resolve_files(directory)
    _import_runtime()
    _verify(model, MODEL_SHA256, "model.onnx")
    _verify(tokenizer, TOKENIZER_SHA256, "tokenizer.json")
    _verify(config, CONFIG_SHA256, "config.json")
    return _open(model, tokenizer, config)


def _load_remote() -> OnnxNameStage:
    _import_runtime()
    model, tokenizer, config = _download_files()
    _verify(model, MODEL_SHA256, "model.onnx")
    _verify(tokenizer, TOKENIZER_SHA256, "tokenizer.json")
    _verify(config, CONFIG_SHA256, "config.json")
    return _open(model, tokenizer, config)


def _resolve_files(directory: Path) -> tuple[Path, Path, Path]:
    directory = directory.expanduser()
    if not directory.exists():
        raise FileNotFoundError(
            "ONNX PII model directory does not exist: "
            f"{directory}. Pass model_path, or set {ENV_MODEL_PATH}, "
            "to a directory that contains model.onnx, tokenizer.json, and config.json."
        )
    if not directory.is_dir():
        raise ValueError(f"ONNX PII model path must be a directory: {directory}")
    nested = directory / "onnx"
    if (nested / "model.onnx").is_file() or (nested / "tokenizer.json").is_file():
        folder = nested
    else:
        folder = directory
    model = folder / "model.onnx"
    tokenizer = folder / "tokenizer.json"
    config = folder / "config.json"
    missing = [
        str(path.relative_to(directory))
        for path in (model, tokenizer, config)
        if not path.is_file()
    ]
    if missing:
        names = ", ".join(missing)
        raise FileNotFoundError(
            f"ONNX PII model directory {directory} is missing {names}. Refusing to load."
        )
    return model, tokenizer, config


def _verify(path: Path, expected: str, label: str) -> None:
    actual = _sha256_file(path)
    if actual != expected:
        raise ValueError(
            f"{label} sha256 mismatch for {path}: expected {expected}, got {actual}. "
            "Refusing to load unverified weights."
        )


def _sha256_file(path: Path) -> str:
    return sha256_file(path)


def open_verified_stage(
    model: Path, tokenizer: Path, config: Path, spec: OnnxModelSpec
) -> OnnxNameStage:
    """Open a stage whose files have already matched ``spec``."""
    stage = _open(model, tokenizer, config)
    stage.model = spec.name
    stage._cls_token = spec.cls_token
    stage._sep_token = spec.sep_token
    stage._pad_token = spec.pad_token
    return stage


def _open(model: Path, tokenizer: Path, config: Path) -> OnnxNameStage:
    np, ort, tokenizer_cls, truncation_cls = _import_runtime()
    compiled = tokenizer_cls.from_file(str(tokenizer))
    compiled.truncation = truncation_cls(
        max_length=MAX_LENGTH, strategy="longest_first", direction="right"
    )
    session = _create_session(ort, model)
    _require_signature(session)
    id2label = _read_id2label(config)
    return OnnxNameStage(session, compiled.compile(), np, id2label)


def _import_runtime() -> tuple[Any, Any, Any, Any]:
    try:
        import numpy as np
        import onnxruntime as ort  # type: ignore[import-untyped]
        from tokenizers import Tokenizer, Truncation
    except ImportError as exc:
        raise ImportError(_MISSING_EXTRA) from exc
    return np, ort, Tokenizer, Truncation


def _create_session(ort: Any, model: Path) -> Any:
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    return ort.InferenceSession(
        str(model),
        sess_options=options,
        providers=["CPUExecutionProvider"],
    )


def _require_signature(session: Any) -> None:
    inputs = [item.name for item in session.get_inputs()]
    outputs = [item.name for item in session.get_outputs()]
    if inputs != ["input_ids", "attention_mask"] or outputs != ["logits"]:
        raise RuntimeError(
            "ONNX PII model signature was "
            f"inputs {inputs} and outputs {outputs}. "
            "Expected input_ids, attention_mask, and logits. Refusing to score."
        )


def _read_id2label(path: Path) -> dict[int, str]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    raw = payload.get("id2label")
    if not isinstance(raw, dict):
        raise RuntimeError("ONNX PII config.json has no id2label map")
    labels = {int(key): str(value) for key, value in raw.items()}
    if labels.get(1) != "B-PER" or labels.get(2) != "I-PER":
        raise RuntimeError("ONNX PII config.json does not label B-PER and I-PER")
    return labels


def _download_files() -> tuple[Path, Path, Path]:
    try:
        from huggingface_hub import hf_hub_download
    except ImportError as exc:
        raise ImportError(_MISSING_EXTRA) from exc
    try:
        model = hf_hub_download(
            repo_id=MODEL_REPO, filename="onnx/model.onnx", revision=MODEL_REVISION
        )
        tokenizer = hf_hub_download(
            repo_id=MODEL_REPO, filename="onnx/tokenizer.json", revision=MODEL_REVISION
        )
        config = hf_hub_download(
            repo_id=MODEL_REPO, filename="onnx/config.json", revision=MODEL_REVISION
        )
    except Exception as exc:
        message = str(exc).splitlines()[0][:300]
        raise RuntimeError(
            "Could not download the pinned ONNX PII model "
            f"{MODEL_REPO}@{MODEL_REVISION}. Pass model_path or set {ENV_MODEL_PATH} "
            f"to a local directory. Underlying error: {type(exc).__name__}: {message}"
        ) from exc
    return Path(model), Path(tokenizer), Path(config)


def _content_encoding(tokenizer: Any, text: str) -> tuple[list[int], list[str]]:
    encoded = tokenizer.encode(text, add_special_tokens=False, truncation=None)
    tokens = list(tokenizer.tokenize(text, add_special_tokens=False, truncation=None))
    ids = [int(token_id) for token_id in encoded.ids]
    if len(tokens) != len(ids):
        raise RuntimeError("ONNX PII tokenizer produced a mismatched token count")
    return ids, tokens


def merge_person_spans(spans: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    """Drop a span that overlaps a longer span. Equal overlaps keep the first."""
    ordered = sorted(spans, key=lambda item: (item[0], -(item[1] - item[0]), item[1]))
    kept: list[tuple[int, int, str]] = []
    for span in ordered:
        replaced = False
        for index, existing in enumerate(kept):
            if span[1] <= existing[0] or span[0] >= existing[1]:
                continue
            if (span[1] - span[0]) > (existing[1] - existing[0]):
                kept[index] = span
            replaced = True
            break
        if not replaced:
            kept.append(span)
    kept.sort(key=lambda item: (item[0], item[1]))
    unique: list[tuple[int, int, str]] = []
    for span in kept:
        if not unique or unique[-1] != span:
            unique.append(span)
    return unique


def softmax(np: Any, logits: Any) -> Any:
    """Numerically stable softmax over the last axis. Logits stay logits."""
    values = np.asarray(logits, dtype=np.float64)
    shifted = values - values.max(axis=-1, keepdims=True)
    exp = np.exp(shifted)
    return exp / exp.sum(axis=-1, keepdims=True)


def _labels_from_logits(np: Any, logits: Any, id2label: dict[int, str]) -> list[str]:
    values = np.asarray(logits, dtype=np.float64)
    if values.ndim != 2 or values.shape[1] < 3 or bool(np.any(~np.isfinite(values))):
        raise RuntimeError("ONNX PII logits must be a finite token-by-label matrix")
    chosen = softmax(np, values).argmax(axis=1)
    labels = []
    for index in chosen:
        label = id2label.get(int(index))
        if label is None:
            raise RuntimeError("ONNX PII model predicted a label outside id2label")
        labels.append(label)
    return labels


def align_tokens(text: str, tokens: list[str]) -> list[tuple[int, int] | None]:
    """Map each token onto a character span with a forward-only cursor."""
    offsets: list[tuple[int, int] | None] = []
    cursor = 0
    for token in tokens:
        if token in _SPECIAL or token == "":
            offsets.append(None)
            continue
        continuation = token.startswith("##")
        piece = token[2:] if continuation else token
        if piece == "":
            offsets.append(None)
            continue
        if not continuation:
            while cursor < len(text) and text[cursor].isspace():
                cursor += 1
        if text.startswith(piece, cursor):
            offsets.append((cursor, cursor + len(piece)))
            cursor += len(piece)
            continue
        if continuation:
            offsets.append(None)
            continue
        found = text.find(piece, cursor)
        if found == -1:
            offsets.append(None)
            continue
        offsets.append((found, found + len(piece)))
        cursor = found + len(piece)
    return offsets


def _word_char(char: str) -> bool:
    return char.isalnum() or char == "_"


def word_bounded(text: str, start: int, end: int) -> bool:
    """Return whether ``text[start:end]`` starts and ends on a word boundary."""
    if start < 0 or end > len(text) or start >= end:
        return False
    if start > 0 and _word_char(text[start - 1]):
        return False
    return not (end < len(text) and _word_char(text[end]))


def _word_piece(text: str, start: int, end: int) -> bool:
    return start < end and all(_word_char(char) for char in text[start:end])


def person_spans(
    text: str,
    labels: list[str],
    offsets: list[tuple[int, int] | None],
) -> list[tuple[int, int, str]]:
    """Build ``PER`` spans. ``ORG``, ``LOC``, and ``MISC`` are ignored.

    A WordPiece continuation that still sits inside the same word stays in
    the active ``PER`` span when the model tags it ``B-PER``, ``I-PER``, or
    ``O``. A non-``PER`` entity label does not continue that span.
    """
    spans: list[tuple[int, int, str]] = []
    start: int | None = None
    end: int | None = None

    def close() -> None:
        nonlocal start, end
        if start is None or end is None:
            start = None
            end = None
            return
        left, right = start, end
        while left < right and text[left].isspace():
            left += 1
        while right > left and text[right - 1].isspace():
            right -= 1
        if word_bounded(text, left, right):
            spans.append((left, right, text[left:right]))
        start = None
        end = None

    for label, offset in zip(labels, offsets, strict=True):
        if offset is None:
            close()
            continue
        token_start, token_end = offset
        same_word = (
            start is not None
            and end is not None
            and token_start == end
            and _word_piece(text, token_start, token_end)
        )
        if same_word and label in {"B-PER", "I-PER", "O"}:
            end = token_end
            continue
        if label not in {"B-PER", "I-PER"}:
            close()
            continue
        if (
            label == "I-PER"
            and start is not None
            and end is not None
            and token_start >= end
            and _word_piece(text, token_start, token_end)
        ):
            end = token_end
            continue
        close()
        start = token_start
        end = token_end
    close()
    return spans
