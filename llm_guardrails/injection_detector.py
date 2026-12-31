"""Prompt-injection detection via pattern matching and heuristic scoring.

Thin Python wrapper around the Rust ``_core`` implementation.  The Rust
engine provides compiled regex matching for all detection rules.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, cast, get_args

from pydantic import BaseModel, ConfigDict, SerializerFunctionWrapHandler, model_serializer

from llm_guardrails._core import (
    injection_analyse,
    injection_analyse_batch,
    injection_list_rules,
    injection_score,
    injection_score_batch,
)
from llm_guardrails._threads import run_blocking

ONNX_RULE = "onnx_prompt_injection"


class InjectionMl(BaseModel):
    """ONNX stage detail. Present on an analysis only when that stage ran."""

    score: float
    """Injection-class probability from the pinned classifier."""

    model: str
    """Hugging Face repo id of the pinned weights."""


class InjectionResult(BaseModel):
    """Result of an injection-detection scan."""

    score: float
    """Injection-likelihood score in [0.0, 1.0]."""

    is_injection: bool
    """Whether the score exceeds the configured threshold."""

    matched_rules: list[str]
    """Human-readable labels of the rules that fired."""

    ml: InjectionMl | None = None
    """ONNX score when that stage ran. Omitted from dumps when the stage did not run."""

    @model_serializer(mode="wrap")
    def _omit_idle_ml(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data = handler(self)
        if isinstance(data, dict) and data.get("ml") is None:
            data.pop("ml", None)
        return cast(dict[str, Any], data)


ContextSource = Literal["document", "tool", "mcp"]
CONTEXT_SOURCES = frozenset(get_args(ContextSource))
_CONTEXT_KEYS = frozenset({"text", "source", "id"})


class ContextItem(BaseModel):
    """One retrieved document, tool result, or MCP payload to scan."""

    model_config = ConfigDict(extra="forbid")

    text: str
    source: ContextSource
    id: str | None = None


class ContextItemResult(BaseModel):
    """The existing injection result for one context item."""

    id: str | None
    source: str
    injection: InjectionResult


class ContextGuardResult(BaseModel):
    """Per-item injection results and whether any item should be blocked."""

    items: list[ContextItemResult]
    blocked: bool


class InjectionDetector:
    """Score and classify user prompts for injection risk.

    The text is normalised before the rules run: NFKC, invisible characters
    removed, non-ASCII characters folded with the UTS #39 confusable
    skeleton, and spaced-out letters collapsed. ASCII is left as written.
    The jailbreak token ``DAN`` is matched in uppercase only, so
    a person named Dan is not flagged. ``do anything now`` still matches in
    any case.

    ``threshold`` is the score at or above which ``detect`` returns ``True``.
    It defaults to ``0.5``.

    ``use_ml=True`` adds the pinned local ONNX classifier and returns
    ``max(regex_score, onnx_score)``. That stage is experimental. The
    classifier runs only when the regex score is below ``1.0``. One
    detector serializes ``session.run`` on a single lock. ``model_path`` or
    ``FERROGUARD_INJECTION_MODEL`` selects a pre-seeded directory and does
    not use the network. With neither one set, the optional ``ml`` extra
    downloads the pinned revision. ``InjectionDetector()`` does not enable
    this stage and does not read that variable. Pipeline blocking stays
    off unless ``injection_blocking=True``.
    """

    def __init__(
        self,
        threshold: float = 0.5,
        *,
        use_ml: bool = False,
        model_path: str | Path | None = None,
    ) -> None:
        """Set the threshold, and load the ONNX stage only when asked."""
        self.threshold = _require_threshold(threshold)
        if not isinstance(use_ml, bool):
            raise TypeError(f"use_ml must be a bool, not {type(use_ml).__name__}")
        if model_path is not None and not use_ml:
            raise ValueError("model_path requires use_ml=True")
        self.use_ml = use_ml
        self._stage: Any = None
        if use_ml:
            from llm_guardrails.injection_ml import load_stage

            self._stage = load_stage(model_path)

    def _result(self, text: str, threshold: float) -> InjectionResult:
        regex, _is_injection, matched_rules = injection_analyse(text, threshold)
        ml_score: float | None = None
        if self._stage is not None and regex < 1.0:
            ml_score = float(self._stage.score(text))
            if ml_score >= threshold:
                matched_rules = [*matched_rules, ONNX_RULE]
        combined = regex if ml_score is None else max(regex, ml_score)
        detail = None if ml_score is None else InjectionMl(score=ml_score, model=self._stage.model)
        return InjectionResult(
            score=combined,
            is_injection=combined >= threshold,
            matched_rules=matched_rules,
            ml=detail,
        )

    def score(self, text: str) -> float:
        """Return an injection-likelihood score in ``[0.0, 1.0]``."""
        if self._stage is None:
            return injection_score(text)
        return self._result(text, self.threshold).score

    async def score_async(self, text: str) -> float:
        """Async ``score``. The result matches the sync call."""
        return await run_blocking(self.score, text)

    def score_batch(self, texts: list[str]) -> list[float]:
        """Score each text, in order, in one core call."""
        if self._stage is None:
            return injection_score_batch(texts)
        return [self.score(text) for text in texts]

    async def score_batch_async(self, texts: list[str]) -> list[float]:
        """Async ``score_batch``. The result matches the sync call."""
        return await run_blocking(self.score_batch, texts)

    def detect(self, text: str, threshold: float | None = None) -> bool:
        """Return ``True`` if the text is classified as a prompt injection."""
        effective = self.threshold if threshold is None else _require_threshold(threshold)
        return self.score(text) >= effective

    async def detect_async(self, text: str, threshold: float | None = None) -> bool:
        """Async ``detect``. The result matches the sync call."""
        return await run_blocking(self.detect, text, threshold)

    def analyse(self, text: str, threshold: float | None = None) -> InjectionResult:
        """Full analysis with score, boolean flag, and matched-rule labels."""
        effective = self.threshold if threshold is None else _require_threshold(threshold)
        if self._stage is None:
            score, is_injection, matched_rules = injection_analyse(text, effective)
            return InjectionResult(
                score=score,
                is_injection=is_injection,
                matched_rules=matched_rules,
            )
        return self._result(text, effective)

    async def analyse_async(self, text: str, threshold: float | None = None) -> InjectionResult:
        """Async ``analyse``. The result matches the sync call."""
        return await run_blocking(self.analyse, text, threshold)

    def analyse_batch(
        self, texts: list[str], threshold: float | None = None
    ) -> list[InjectionResult]:
        """Analyse each text, in order, in one core call."""
        effective = self.threshold if threshold is None else _require_threshold(threshold)
        if self._stage is None:
            return [
                InjectionResult(score=score, is_injection=is_injection, matched_rules=matched_rules)
                for score, is_injection, matched_rules in injection_analyse_batch(texts, effective)
            ]
        return [self._result(text, effective) for text in texts]

    async def analyse_batch_async(
        self, texts: list[str], threshold: float | None = None
    ) -> list[InjectionResult]:
        """Async ``analyse_batch``. The result matches the sync call."""
        return await run_blocking(self.analyse_batch, texts, threshold)

    def list_rules(self) -> list[dict[str, str | float]]:
        """Return a human-readable list of all active detection rules."""
        return injection_list_rules()

    async def list_rules_async(self) -> list[dict[str, str | float]]:
        """Async ``list_rules``. The result matches the sync call."""
        return await run_blocking(self.list_rules)


def guard_context(
    items: Sequence[ContextItem | Mapping[str, Any]],
    *,
    threshold: float = 0.5,
) -> ContextGuardResult:
    """Scan retrieved context before it reaches the model.

    Each item is ``text`` plus a ``source`` of ``document``, ``tool``, or
    ``mcp``, and an optional ``id``. The injection score is the same one
    ``InjectionDetector.analyse`` returns. ``blocked`` is true when any item
    is at or above ``threshold`` (default ``0.5``). This does not add rules.
    The same misses that apply to a user prompt apply to a document or a
    tool result. See the blind injection numbers on the eval guide.
    """
    threshold = _require_threshold(threshold)
    if isinstance(items, (str, bytes)) or not isinstance(items, Sequence):
        raise TypeError(f"items must be a sequence of context items, not {type(items).__name__}")
    parsed = [_read_context_item(index, item) for index, item in enumerate(items)]
    analysed = InjectionDetector(threshold=threshold).analyse_batch(
        [text for text, _source, _item_id in parsed]
    )
    results = [
        ContextItemResult(id=item_id, source=source, injection=injection)
        for (_text, source, item_id), injection in zip(parsed, analysed, strict=True)
    ]
    return ContextGuardResult(
        items=results,
        blocked=any(item.injection.is_injection for item in results),
    )


async def guard_context_async(
    items: Sequence[ContextItem | Mapping[str, Any]],
    *,
    threshold: float = 0.5,
) -> ContextGuardResult:
    """Async ``guard_context``. The result matches the sync call."""
    return await run_blocking(guard_context, items, threshold=threshold)


def _read_context_item(index: int, item: object) -> tuple[str, str, str | None]:
    if isinstance(item, ContextItem):
        text: object = item.text
        source: object = item.source
        item_id: object = item.id
    elif isinstance(item, Mapping):
        unknown = [str(key) for key in item if key not in _CONTEXT_KEYS]
        if unknown:
            names = ", ".join(sorted(unknown))
            raise ValueError(f"items[{index}] has unknown key(s): {names}")
        text = item.get("text")
        source = item.get("source")
        item_id = item.get("id")
    else:
        raise TypeError(f"items[{index}] must be a context item, not {type(item).__name__}")
    if not isinstance(text, str):
        raise TypeError(f"items[{index}].text must be str, not {type(text).__name__}")
    if text.strip() == "":
        raise ValueError(f"items[{index}].text must not be empty")
    if not isinstance(source, str):
        raise TypeError(f"items[{index}].source must be str, not {type(source).__name__}")
    if source not in CONTEXT_SOURCES:
        raise ValueError(
            f"items[{index}].source must be one of document, tool, mcp, not {source!r}"
        )
    if item_id is not None and not isinstance(item_id, str):
        raise TypeError(f"items[{index}].id must be str or null, not {type(item_id).__name__}")
    if isinstance(item_id, str) and item_id.strip() == "":
        raise ValueError(f"items[{index}].id must not be empty")
    return text, source, item_id


def _require_threshold(threshold: object) -> float:
    """Reject a bool, a non-number, NaN, or a value outside ``[0, 1]``."""
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        raise TypeError(f"threshold must be a number, not {type(threshold).__name__}")
    if not (0 <= threshold <= 1):
        raise ValueError("threshold must be between 0 and 1")
    return float(threshold)
