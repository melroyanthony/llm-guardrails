"""Optional local ONNX person-name stage for PII redaction.

Imported only when ``PIIRedactor(use_ml=True)`` is constructed. The base
install does not import this module. A local directory is hashed and loaded
with no Hugging Face call. The hub is imported only for the download path,
after the runtime extra is present, and the download is hashed before a
session exists.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any

MODEL_REPO = "dslim/distilbert-NER"
MODEL_REVISION = "dfa2838a127384aabb82ed7719e16dab84c42a2a"
MODEL_SHA256 = "4440f9fc64cd28ac75d83a38d89716f25947799640cd0e5f1f9f6e57b9c14160"
TOKENIZER_SHA256 = "cb26b43c98e8266ae3e99c2a583cf8315d73b33a17e6b20b4df7ff1f22392d34"
CONFIG_SHA256 = "8f9f01d47f61087197f9fa85185d4a7a6248333c15af1b221aa5e8b9b76462b5"
ENV_MODEL_PATH = "FERROGUARD_PII_MODEL"
MAX_LENGTH = 512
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
    ) -> None:
        """Keep a compiled tokenizer, the label map, and a locked session."""
        self.model = MODEL_REPO
        self._session = session
        self._tokenizer = tokenizer
        self._np = numpy_module
        self._id2label = id2label
        self._lock = threading.Lock()

    def person_spans(self, text: str) -> list[tuple[int, int, str]]:
        """Return word-bounded ``PER`` spans as ``(start, end, text)``."""
        tokens = list(self._tokenizer.tokenize(text))
        encoded = self._tokenizer.encode(text)
        if len(tokens) != len(encoded.ids):
            raise RuntimeError("ONNX PII tokenizer produced a mismatched token count")
        np = self._np
        ids = np.asarray([encoded.ids], dtype=np.int64)
        mask = np.asarray([encoded.attention_mask], dtype=np.int64)
        with self._lock:
            logits = self._session.run(None, {"input_ids": ids, "attention_mask": mask})[0][0]
        labels = _labels_from_logits(np, logits, self._id2label)
        offsets = align_tokens(text, tokens)
        return person_spans(text, labels, offsets)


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
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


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


def person_spans(
    text: str,
    labels: list[str],
    offsets: list[tuple[int, int] | None],
) -> list[tuple[int, int, str]]:
    """Build ``PER`` spans. ``ORG``, ``LOC``, and ``MISC`` are ignored."""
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
        if offset is None or label not in {"B-PER", "I-PER"}:
            close()
            continue
        token_start, token_end = offset
        if label == "I-PER" and start is not None and end is not None and token_start >= end:
            end = token_end
            continue
        close()
        start = token_start
        end = token_end
    close()
    return spans
