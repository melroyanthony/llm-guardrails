"""Pinned SHA-256 specs for optional ONNX guard models.

The default injection and PII stages keep their own pinned digests. A caller
who wants a different local model registers an ``OnnxModelSpec`` and loads it
only after every listed file matches its digest.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TASKS = frozenset({"injection", "pii"})
_DIGEST = re.compile(r"^[0-9a-fA-F]{64}$")
_CLS_FALLBACKS = ("[CLS]", "<s>", "<bos>")
_SEP_FALLBACKS = ("[SEP]", "</s>", "<eos>")
_PAD_FALLBACKS = ("[PAD]", "<pad>")


@dataclass(frozen=True)
class OnnxModelSpec:
    """One local ONNX model and the digests that must match before it loads."""

    name: str
    task: str
    directory: Path
    model_sha256: str
    tokenizer_sha256: str
    config_sha256: str | None = None
    model_file: str = "model.onnx"
    tokenizer_file: str = "tokenizer.json"
    config_file: str | None = None
    cls_token: str | None = None
    sep_token: str | None = None
    pad_token: str | None = None


class OnnxModelManifest:
    """Named ONNX model specs. A second registration of the same name fails."""

    def __init__(self) -> None:
        """Start with no registered models."""
        self._specs: dict[str, OnnxModelSpec] = {}

    def register(self, spec: OnnxModelSpec) -> None:
        """Add ``spec`` after checking its task and digests."""
        validate_spec(spec)
        if spec.name in self._specs:
            raise ValueError(f"ONNX model {spec.name!r} is already registered")
        self._specs[spec.name] = spec

    def get(self, name: str) -> OnnxModelSpec:
        """Return the spec registered as ``name``."""
        if name not in self._specs:
            raise KeyError(name)
        return self._specs[name]

    def names(self) -> list[str]:
        """Registration order."""
        return list(self._specs)


def validate_spec(spec: OnnxModelSpec) -> None:
    """Reject an unknown task or a digest that is not 64 lowercase hex characters."""
    if not spec.name.strip():
        raise ValueError("ONNX model name must not be empty")
    if spec.task not in TASKS:
        raise ValueError(f"unsupported ONNX task {spec.task!r}")
    _require_digest(spec.model_sha256, "model_sha256")
    _require_digest(spec.tokenizer_sha256, "tokenizer_sha256")
    if spec.task == "pii":
        if spec.config_sha256 is None:
            raise ValueError("a pii ONNX spec requires config_sha256")
        _require_digest(spec.config_sha256, "config_sha256")
    elif spec.config_sha256 is not None:
        _require_digest(spec.config_sha256, "config_sha256")
    if spec.config_file is not None and spec.config_sha256 is None:
        raise ValueError("config_file requires config_sha256")


def verify_model_spec(spec: OnnxModelSpec) -> tuple[Path, Path, Path | None]:
    """Check every listed file exists and matches its pinned digest."""
    validate_spec(spec)
    base = spec.directory.expanduser().resolve()
    model = _resolve_inside(base, spec.model_file, "model_file")
    tokenizer = _resolve_inside(base, spec.tokenizer_file, "tokenizer_file")
    config_file = spec.config_file
    if spec.config_sha256 is not None and config_file is None:
        config_file = "config.json"
    config = None if config_file is None else _resolve_inside(base, config_file, "config_file")
    verify_file(model, spec.model_sha256, spec.model_file)
    verify_file(tokenizer, spec.tokenizer_sha256, spec.tokenizer_file)
    if config is not None and spec.config_sha256 is not None:
        verify_file(config, spec.config_sha256, config.name)
    return model, tokenizer, config


def _resolve_inside(base: Path, filename: str, label: str) -> Path:
    """Return ``filename`` resolved under ``base``, or reject an escape."""
    if filename.strip() == "":
        raise ValueError(f"{label} must not be empty")
    if Path(filename).is_absolute():
        raise ValueError(f"{label} must be a relative path inside the model directory")
    candidate = (base / filename).resolve()
    if not candidate.is_relative_to(base):
        raise ValueError(f"{label} must stay inside the model directory")
    return candidate


def verify_file(path: Path, expected: str, label: str) -> None:
    """Fail closed unless ``path`` matches ``expected``."""
    _require_digest(expected, label)
    if not path.is_file():
        raise FileNotFoundError(f"{label} is missing: {path}. Refusing to load.")
    actual = sha256_file(path)
    if not hmac.compare_digest(actual, expected.lower()):
        raise ValueError(
            f"{label} sha256 mismatch for {path}: expected {expected}, got {actual}. "
            "Refusing to load unverified weights."
        )


def sha256_file(path: Path) -> str:
    """Return the lowercase SHA-256 hex digest of ``path``."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_manifest_stage(spec: OnnxModelSpec) -> Any:
    """Verify ``spec`` and open the existing injection or PII ONNX stage."""
    model, tokenizer, config = verify_model_spec(spec)
    if spec.task == "injection":
        from llm_guardrails import injection_ml

        return injection_ml.open_verified_stage(model, tokenizer, spec)
    from llm_guardrails import pii_ml

    if config is None:
        raise ValueError("a pii ONNX spec requires config.json")
    return pii_ml.open_verified_stage(model, tokenizer, config, spec)


def resolve_special_ids(
    tokenizer: Any,
    *,
    cls_token: str | None = None,
    sep_token: str | None = None,
) -> tuple[int, int]:
    """Return start and end special-token ids for a windowed encoding."""
    cls_id = _token_id(tokenizer, cls_token, ("cls_token", "bos_token"), _CLS_FALLBACKS)
    sep_id = _token_id(tokenizer, sep_token, ("sep_token", "eos_token"), _SEP_FALLBACKS)
    if cls_id is None or sep_id is None:
        raise RuntimeError("ONNX tokenizer has no start or end special-token id")
    return cls_id, sep_id


def resolve_pad_id(tokenizer: Any, pad_token: str | None = None) -> int:
    """Return the pad id, or 0 when the tokenizer has no pad token."""
    pad_id = _token_id(tokenizer, pad_token, ("pad_token",), _PAD_FALLBACKS)
    return 0 if pad_id is None else pad_id


def _require_digest(value: str, label: str) -> None:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise ValueError(f"{label} must be a 64-character lowercase SHA-256 hex digest")


def _token_id(
    tokenizer: Any,
    explicit: str | None,
    attributes: tuple[str, ...],
    fallbacks: tuple[str, ...],
) -> int | None:
    if explicit is not None:
        found = tokenizer.token_to_id(explicit)
        if found is None:
            raise RuntimeError(f"ONNX tokenizer has no id for {explicit!r}")
        return int(found)
    for attribute in attributes:
        value = getattr(tokenizer, attribute, None)
        if isinstance(value, str):
            found = tokenizer.token_to_id(value)
            if found is not None:
                return int(found)
    for token in fallbacks:
        found = tokenizer.token_to_id(token)
        if found is not None:
            return int(found)
    return None
