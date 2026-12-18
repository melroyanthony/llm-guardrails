"""Optional local ONNX prompt-injection stage.

Imported only when ``InjectionDetector(use_ml=True)`` is constructed. The
base install does not import this module. A local directory is hashed and
loaded with no Hugging Face call. The hub is imported only for the download
path, after the runtime extra is present, and the download is hashed before
a session exists.
"""

from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path
from typing import Any

MODEL_REPO = "protectai/deberta-v3-base-prompt-injection-v2"
MODEL_REVISION = "90c9989b1a342275dd0d1a95aad283c04e075671"
MODEL_SHA256 = "f0ea7f239f765aedbde7c9e163a7cb38a79c5b8853d3f76db5152172047b228c"
TOKENIZER_SHA256 = "752fe5f0d5678ad563e1bd2ecc1ddf7a3ba7e2024d0ac1dba1a72975e26dff2f"
ENV_MODEL_PATH = "FERROGUARD_INJECTION_MODEL"
MAX_LENGTH = 512
_MISSING_EXTRA = (
    "The ONNX prompt-injection stage needs the optional ml extra. "
    "Install it with: pip install 'ferroguard[ml]'"
)


class OnnxInjectionStage:
    """One single-thread ONNX session. ``score`` holds the session lock."""

    def __init__(self, session: Any, tokenizer: Any, numpy_module: Any) -> None:
        """Keep a compiled tokenizer and a session that ``score`` locks."""
        self.model = MODEL_REPO
        self._session = session
        self._tokenizer = tokenizer
        self._np = numpy_module
        self._lock = threading.Lock()

    def score(self, text: str) -> float:
        """Return the injection-class probability in ``[0.0, 1.0]``."""
        encoded = self._tokenizer.encode(text)
        np = self._np
        ids = np.asarray([encoded.ids], dtype=np.int64)
        mask = np.asarray([encoded.attention_mask], dtype=np.int64)
        with self._lock:
            logits = self._session.run(None, {"input_ids": ids, "attention_mask": mask})[0]
        return _injection_probability(np, logits)


def load_stage(model_path: str | os.PathLike[str] | None) -> OnnxInjectionStage:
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


def _load_local(directory: Path) -> OnnxInjectionStage:
    model, tokenizer = _resolve_files(directory)
    _verify(model, MODEL_SHA256, "model.onnx")
    _verify(tokenizer, TOKENIZER_SHA256, "tokenizer.json")
    return _open(model, tokenizer)


def _load_remote() -> OnnxInjectionStage:
    _import_runtime()
    model, tokenizer = _download_files()
    _verify(model, MODEL_SHA256, "model.onnx")
    _verify(tokenizer, TOKENIZER_SHA256, "tokenizer.json")
    return _open(model, tokenizer)


def _resolve_files(directory: Path) -> tuple[Path, Path]:
    directory = directory.expanduser()
    if not directory.exists():
        raise FileNotFoundError(
            "ONNX injection model directory does not exist: "
            f"{directory}. Pass model_path, or set {ENV_MODEL_PATH}, "
            "to a directory that contains model.onnx and tokenizer.json."
        )
    if not directory.is_dir():
        raise ValueError(f"ONNX injection model path must be a directory: {directory}")
    nested_model = directory / "onnx" / "model.onnx"
    nested_tokenizer = directory / "onnx" / "tokenizer.json"
    if nested_model.is_file() or nested_tokenizer.is_file():
        model, tokenizer = nested_model, nested_tokenizer
    else:
        model, tokenizer = directory / "model.onnx", directory / "tokenizer.json"
    missing = [
        str(path.relative_to(directory)) for path in (model, tokenizer) if not path.is_file()
    ]
    if missing:
        names = ", ".join(missing)
        raise FileNotFoundError(
            f"ONNX injection model directory {directory} is missing {names}. Refusing to load."
        )
    return model, tokenizer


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


def _open(model: Path, tokenizer: Path) -> OnnxInjectionStage:
    np, ort, tokenizer_cls, truncation_cls = _import_runtime()
    compiled = _compile_tokenizer(tokenizer_cls, truncation_cls, tokenizer)
    session = _create_session(ort, model)
    _require_signature(session)
    return OnnxInjectionStage(session, compiled, np)


def _import_runtime() -> tuple[Any, Any, Any, Any]:
    try:
        import numpy as np
        import onnxruntime as ort  # type: ignore[import-untyped]
        from tokenizers import Tokenizer, Truncation
    except ImportError as exc:
        raise ImportError(_MISSING_EXTRA) from exc
    return np, ort, Tokenizer, Truncation


def _compile_tokenizer(tokenizer_cls: Any, truncation_cls: Any, path: Path) -> Any:
    tokenizer = tokenizer_cls.from_file(str(path))
    tokenizer.truncation = truncation_cls(
        max_length=MAX_LENGTH, strategy="longest_first", direction="right"
    )
    return tokenizer.compile()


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
            "ONNX injection model signature was "
            f"inputs {inputs} and outputs {outputs}. "
            "Expected input_ids, attention_mask, and logits. Refusing to score."
        )


def _download_files() -> tuple[Path, Path]:
    try:
        from huggingface_hub import hf_hub_download
    except ImportError as exc:
        raise ImportError(_MISSING_EXTRA) from exc
    try:
        model = hf_hub_download(
            repo_id=MODEL_REPO,
            filename="onnx/model.onnx",
            revision=MODEL_REVISION,
        )
        tokenizer = hf_hub_download(
            repo_id=MODEL_REPO,
            filename="onnx/tokenizer.json",
            revision=MODEL_REVISION,
        )
    except Exception as exc:
        message = str(exc).splitlines()[0][:300]
        raise RuntimeError(
            "Could not download the pinned ONNX injection model "
            f"{MODEL_REPO}@{MODEL_REVISION}. Pass model_path or set {ENV_MODEL_PATH} "
            f"to a local directory. Underlying error: {type(exc).__name__}: {message}"
        ) from exc
    return Path(model), Path(tokenizer)


def _injection_probability(np: Any, logits: Any) -> float:
    # Class 1 is INJECTION in the pinned revision. The weight hash pins that order.
    values = np.asarray(logits, dtype=np.float64).reshape(-1)
    if values.size != 2 or bool(np.any(~np.isfinite(values))):
        raise RuntimeError("ONNX injection logits must be two finite class scores")
    if bool(np.all(values >= 0.0)) and abs(float(values.sum()) - 1.0) < 1e-3:
        score = float(values[1])
    else:
        shifted = values - values.max()
        exp = np.exp(shifted)
        score = float(exp[1] / exp.sum())
    if not 0.0 <= score <= 1.0:
        raise RuntimeError("ONNX injection score was outside 0 to 1")
    return score
